"""Ask questions about your meetings (local retrieval + local LLM).

Transcripts are cut into passages of about a minute, and every summary becomes one
more passage. Each passage is embedded with an Ollama embedding model
(nomic-embed-text) and stored in SQLite. A question is answered from the passages that
best match it, found two ways at once (meaning via embeddings, exact words via the
full-text index, merged with reciprocal-rank fusion), and the LLM cites them as [n].

Indexing is lazy: before answering, meetings whose transcript, summary or speaker names
changed since they were indexed are (re-)embedded. That takes a second or two per
meeting on a GPU.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Callable, Iterator

import numpy as np

from ..config import Settings
from ..diarize.align import Utterance
from ..storage.repository import Repository
from .summarizer import fmt_ts

PASSAGE_SECONDS = 75
PASSAGE_CHARS = 1400
TOP_K = 10
CONTEXT_CHARS = 14000
RRF_K = 60
WHOLE_MEETING_CHARS = 40000   # a single meeting this short is given to the LLM in full
DOC_PREFIX, QUERY_PREFIX = "search_document: ", "search_query: "  # nomic-embed-text task prefixes
_STOP = set("""a an and are as at be been but by can could did do does for from had has have how i if in
into is it its me my of on or our should so than that the their them then there these they this to
us was we were what when where which who whom why will with would you your about any all also just
said say tell meeting meetings""".split())

StatusFn = Callable[[str], None]


class EmbeddingUnavailable(RuntimeError):
    pass


@dataclass
class Passage:
    meeting_id: str
    kind: str                    # transcript | summary
    start: float | None
    end: float | None
    text: str
    title: str = ""
    started_at: str | None = None
    score: float = 0.0


@dataclass
class Answer:
    question: str
    sources: list[Passage] = field(default_factory=list)
    text: str = ""


# ---------------------------------------------------------------- passages
def make_passages(utterances: list[Utterance], seconds: float = PASSAGE_SECONDS,
                  max_chars: int = PASSAGE_CHARS) -> list[tuple[float, float, str]]:
    """Consecutive utterances grouped into ~1-minute passages, overlapping by one utterance."""
    out: list[tuple[float, float, str]] = []
    cur: list[Utterance] = []
    chars = 0
    for u in utterances:
        line = len(u.text) + len(u.speaker) + 14
        if cur and (u.start - cur[0].start > seconds or chars + line > max_chars):
            out.append(_passage(cur))
            cur = cur[-1:] if len(cur) > 1 else []
            chars = sum(len(x.text) + len(x.speaker) + 14 for x in cur)
        cur.append(u)
        chars += line
    if cur and (not out or cur[-1].end > out[-1][1]):
        out.append(_passage(cur))
    return out


def _passage(us: list[Utterance]) -> tuple[float, float, str]:
    return us[0].start, us[-1].end, "\n".join(f"[{fmt_ts(u.start)}] {u.speaker}: {u.text}" for u in us)


def summary_passage(summary) -> str:
    parts = [f"Summary: {summary.tldr}"]
    for title, items in (("Decisions", summary.decisions), ("Key points", summary.key_points),
                         ("Open questions", summary.open_questions), ("Risks", summary.risks_blockers)):
        if items:
            parts.append(f"{title}: " + "; ".join(items))
    if summary.action_items:
        parts.append("Action items: " + "; ".join(
            f"{a.task} ({a.owner or 'unassigned'}{', due ' + a.due if a.due else ''})" for a in summary.action_items))
    return "\n".join(parts)


def keyword_query(question: str) -> str | None:
    """FTS5 query that matches any meaningful word of the question (ranked by bm25)."""
    words = {w for w in re.findall(r"[A-Za-z0-9]+", question.lower()) if w not in _STOP and len(w) > 1}
    return " OR ".join(f'"{w}"*' for w in sorted(words)) or None


def _to_blob(v: np.ndarray) -> bytes:
    return np.asarray(v, dtype=np.float32).tobytes()


def _normalize(m: np.ndarray) -> np.ndarray:
    n = np.linalg.norm(m, axis=-1, keepdims=True)
    return m / np.maximum(n, 1e-9)


# ---------------------------------------------------------------- engine
class AskEngine:
    def __init__(self, settings: Settings, repo: Repository, client=None):
        self.settings = settings
        self.repo = repo
        self._client = client
        self._matrix: np.ndarray | None = None   # all embeddings (rows = _rows)
        self._rows: list[tuple] = []

    @property
    def client(self):
        if self._client is None:
            import ollama

            self._client = ollama.Client(host=self.settings.ollama_host)
        return self._client

    # ------------------------------------------------------------ indexing
    def _embed(self, texts: list[str]) -> np.ndarray:
        try:
            resp = self.client.embed(model=self.settings.embed_model, input=texts)
        except Exception as e:
            msg = str(e)
            if "not found" in msg.lower() or "pull" in msg.lower():
                raise EmbeddingUnavailable(
                    f"The embedding model isn't installed. Run: ollama pull {self.settings.embed_model}") from e
            raise EmbeddingUnavailable(f"Ollama embedding failed ({e.__class__.__name__}: {msg})") from e
        return _normalize(np.asarray(resp.embeddings, dtype=np.float32))

    def _signature(self, mid: str) -> str:
        folder = self.repo.folder(mid)
        h = hashlib.sha1()
        for name in ("transcript.json", "summary.json", "speakers.json"):
            p = folder / name
            if p.exists():
                st = p.stat()
                h.update(f"{name}:{st.st_size}:{st.st_mtime_ns};".encode())
        m = self.repo.get_meeting(mid) or {}
        h.update((m.get("title") or "").encode())
        return h.hexdigest()

    def stale_meetings(self) -> list[str]:
        with self.repo.db.connect() as con:
            indexed = {r["meeting_id"]: (r["signature"], r["model"])
                       for r in con.execute("SELECT * FROM chunk_index")}
            mids = [r["id"] for r in con.execute(
                "SELECT id FROM meetings WHERE id IN (SELECT DISTINCT meeting_id FROM utterances)")]
        model = self.settings.embed_model
        return [m for m in mids if indexed.get(m) != (self._signature(m), model)]

    def index_meeting(self, mid: str) -> int:
        from ..speakers import name_utterances

        names = self.repo.speaker_names(mid)
        utts = name_utterances(self.repo.transcript(mid), names)
        m = self.repo.get_meeting(mid) or {}
        header = f"Meeting: {m.get('title') or mid} ({(m.get('started_at') or '')[:10]})\n"
        rows: list[tuple[str, float | None, float | None, str]] = [
            ("transcript", s, e, t) for s, e, t in make_passages(utts)]
        summary = self.repo.summary(mid)
        if summary is not None:
            from ..speakers import name_summary

            rows.append(("summary", None, None, summary_passage(name_summary(summary, names))))
        vectors = self._embed([DOC_PREFIX + header + r[3] for r in rows]) if rows else np.zeros((0, 0))
        signature = self._signature(mid)
        with self.repo.db.connect() as con:
            con.execute("DELETE FROM chunks WHERE meeting_id=?", (mid,))
            con.executemany(
                "INSERT INTO chunks (meeting_id, kind, start, end, text, embedding) VALUES (?,?,?,?,?,?)",
                [(mid, k, s, e, t, _to_blob(v)) for (k, s, e, t), v in zip(rows, vectors)])
            con.execute("INSERT INTO chunk_index (meeting_id, signature, model) VALUES (?,?,?) "
                        "ON CONFLICT(meeting_id) DO UPDATE SET signature=excluded.signature, model=excluded.model",
                        (mid, signature, self.settings.embed_model))
        self._matrix = None
        return len(rows)

    def ensure_index(self, status: StatusFn | None = None) -> int:
        stale = self.stale_meetings()
        for i, mid in enumerate(stale, 1):
            if status:
                status(f"Indexing meetings for search ({i}/{len(stale)})…")
            self.index_meeting(mid)
        return len(stale)

    def _load(self) -> None:
        if self._matrix is not None:
            return
        with self.repo.db.connect() as con:
            rows = con.execute(
                """SELECT c.id, c.meeting_id, c.kind, c.start, c.end, c.text, c.embedding, m.title, m.started_at
                   FROM chunks c JOIN meetings m ON m.id = c.meeting_id""").fetchall()
        self._rows = [tuple(r) for r in rows]
        self._matrix = (np.stack([np.frombuffer(r["embedding"], dtype=np.float32) for r in rows])
                        if rows else np.zeros((0, 1), dtype=np.float32))

    # ------------------------------------------------------------ retrieval
    def _in_scope(self, row, meeting_id: str | None, since: datetime | None) -> bool:
        if meeting_id and row[1] != meeting_id:
            return False
        if since and (row[8] or "") < since.isoformat(timespec="seconds"):
            return False
        return True

    def retrieve(self, question: str, meeting_id: str | None = None, since: datetime | None = None,
                 k: int = TOP_K) -> list[Passage]:
        self._load()
        ranked: dict[int, float] = {}  # row index -> fused score

        if len(self._rows):
            q = self._embed([QUERY_PREFIX + question])[0]
            sims = self._matrix @ q
            order = [i for i in np.argsort(-sims) if self._in_scope(self._rows[i], meeting_id, since)]
            for rank, i in enumerate(order[: k * 3]):
                ranked[int(i)] = ranked.get(int(i), 0.0) + 1.0 / (RRF_K + rank)

        fts = keyword_query(question)
        if fts and len(self._rows):
            with self.repo.db.connect() as con:
                hits = con.execute(
                    """SELECT f.meeting_id, u.start FROM utterances_fts f
                       JOIN utterances u ON u.meeting_id = f.meeting_id AND u.idx = CAST(f.idx AS INTEGER)
                       WHERE utterances_fts MATCH ? ORDER BY bm25(utterances_fts) LIMIT 200""", (fts,)).fetchall()
            by_meeting: dict[str, list[int]] = {}
            for i, r in enumerate(self._rows):
                if r[2] == "transcript":
                    by_meeting.setdefault(r[1], []).append(i)
            rank = 0
            seen: set[int] = set()
            for h in hits:
                for i in by_meeting.get(h["meeting_id"], []):
                    r = self._rows[i]
                    if r[3] <= h["start"] <= r[4] + 0.5 and self._in_scope(r, meeting_id, since):
                        if i not in seen:
                            seen.add(i)
                            ranked[i] = ranked.get(i, 0.0) + 1.0 / (RRF_K + rank)
                            rank += 1
                        break

        best = sorted(ranked, key=lambda i: -ranked[i])[:k]
        out = []
        for i in best:
            r = self._rows[i]
            out.append(Passage(r[1], r[2], r[3], r[4], r[5], r[7] or r[1], r[8], ranked[i]))
        return out

    # ------------------------------------------------------------ answering
    def _whole_meeting(self, meeting_id: str) -> list[Passage] | None:
        """A short meeting is passed in full (with its summary), which beats retrieval."""
        self._load()
        rows = [r for r in self._rows if r[1] == meeting_id]
        if not rows or sum(len(r[5]) for r in rows) > WHOLE_MEETING_CHARS:
            return None
        rows.sort(key=lambda r: (r[2] != "summary", r[3] or 0))
        return [Passage(r[1], r[2], r[3], r[4], r[5], r[7] or r[1], r[8]) for r in rows]

    def ask(self, question: str, history: list[tuple[str, str]] | None = None, meeting_id: str | None = None,
            days: int | None = None, status: StatusFn | None = None) -> Iterator[str | Answer]:
        """Yields an Answer (with sources, before any text), then the answer text in pieces."""
        status = status or (lambda _m: None)
        self.ensure_index(status)
        status("Searching your meetings…")
        since = datetime.now() - timedelta(days=days) if days else None
        query = question if not history else f"{history[-1][0]}\n{question}"
        sources = (self._whole_meeting(meeting_id) if meeting_id else None) or self.retrieve(query, meeting_id, since)
        answer = Answer(question, sources)
        yield answer
        if not sources:
            text = ("I couldn't find anything about that in your meetings." if not meeting_id
                    else "That meeting has no transcript to search yet.")
            answer.text = text
            yield text
            return

        status("Thinking…")
        context, used = [], 0
        sources_in_order = sorted(range(len(sources)), key=lambda i: (sources[i].started_at or "", sources[i].start or 0))
        numbering = {i: n for n, i in enumerate(sources_in_order, 1)}
        answer.sources = [sources[i] for i in sources_in_order]
        for i in sources_in_order:
            p = sources[i]
            block = (f"[{numbering[i]}] Meeting \"{p.title}\" on {(p.started_at or '?')[:10]}"
                     f"{' (summary)' if p.kind == 'summary' else ''}:\n{p.text}")
            if used + len(block) > CONTEXT_CHARS and context:
                break
            context.append(block)
            used += len(block)

        system = (
            "You answer questions about the user's own work meetings, using only the meeting excerpts provided. "
            f"The user is {self.settings.my_name}; transcript lines labeled with that name are the user. "
            f"Today is {datetime.now():%A, %Y-%m-%d}. "
            "Cite the excerpts you used with their numbers in square brackets, like [2] or [1][3], right after "
            "the statement they support. If the excerpts don't answer the question, say so plainly instead of "
            "guessing. Be concise: a few sentences or a short list. Use the people's names as written."
        )
        messages = [{"role": "system", "content": system}]
        for q, a in (history or [])[-2:]:
            messages += [{"role": "user", "content": q}, {"role": "assistant", "content": a}]
        messages.append({"role": "user", "content": "Meeting excerpts:\n\n" + "\n\n".join(context)
                         + f"\n\nQuestion: {question}"})
        chars = sum(len(m["content"]) for m in messages)
        num_ctx = min(self.settings.llm_max_ctx, max(8192, -(-int(chars / 3.5 + 2048) // 4096) * 4096))
        stream = self.client.chat(model=self.settings.llm_model, messages=messages, stream=True,
                                  options={"num_ctx": num_ctx, "temperature": 0.2}, think=False)
        for part in stream:
            piece = part.message.content or ""
            if piece:
                answer.text += piece
                yield piece

"""Read/write access to meetings, transcripts, summaries, action items and search."""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from datetime import datetime
from difflib import SequenceMatcher
from pathlib import Path

from ..diarize.align import Utterance
from ..llm.schema import MeetingSummary
from ..pipeline.process import load_summary, load_transcript, read_meta, render_outputs, write_meta
from ..speakers import apply_names, load_names, name_summary, name_utterances, save_names
from .db import Database


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _norm_task(t: str) -> str:
    return " ".join("".join(c for c in t.lower() if c.isalnum() or c.isspace()).split())


_STOP = set("a an the to of for and or with by on in at from is are be will should need needs this that it its "
            "their his her our your my me you we they them up about into".split())


def _same_task(a: str, b: str, owner_a: str | None, owner_b: str | None) -> bool:
    """Fuzzy match two (normalized) task texts from different summary runs of the same meeting."""
    if owner_a and owner_b and _norm_task(owner_a) != _norm_task(owner_b):
        return False
    if a == b or SequenceMatcher(None, a, b).ratio() >= 0.85:
        return True
    wa = {w for w in a.split() if w not in _STOP}
    wb = {w for w in b.split() if w not in _STOP}
    short, long_ = (wa, wb) if len(wa) <= len(wb) else (wb, wa)
    # "Send the load test report" vs "Sarah to send load test report by Thursday"
    return len(short) >= 3 and len(short & long_) / len(short) >= 0.8


@dataclass
class SearchHit:
    meeting_id: str
    title: str
    started_at: str | None
    start: float
    speaker: str
    snippet: str


class Repository:
    def __init__(self, db: Database, meetings_dir: Path):
        self.db = db
        self.meetings_dir = Path(meetings_dir)

    # ------------------------------------------------------------------ folders <-> db
    def folder(self, meeting_id: str) -> Path:
        return self.meetings_dir / meeting_id

    def ingest(self, meeting_dir: Path) -> str:
        """Index (or re-index) one meeting folder. Keeps done flags of matching action items."""
        meeting_dir = Path(meeting_dir)
        mid = meeting_dir.name
        meta = read_meta(meeting_dir)
        summary = load_summary(meeting_dir)
        utterances = load_transcript(meeting_dir) if (meeting_dir / "transcript.json").exists() else []
        names = load_names(meeting_dir)

        with self.db.connect() as con:
            con.execute(
                """INSERT INTO meetings (id, folder, title, started_at, duration_sec, status, error, source_file,
                                         whisper_model, llm_model, tldr, updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(id) DO UPDATE SET folder=excluded.folder, title=excluded.title,
                     started_at=excluded.started_at, duration_sec=excluded.duration_sec, status=excluded.status,
                     error=excluded.error, source_file=excluded.source_file, whisper_model=excluded.whisper_model,
                     llm_model=excluded.llm_model, tldr=excluded.tldr, updated_at=excluded.updated_at""",
                (
                    mid, str(meeting_dir), meta.get("title"), meta.get("started_at"), meta.get("duration_sec"),
                    meta.get("status"), meta.get("error"), meta.get("source_file"), meta.get("whisper_model"),
                    meta.get("llm_model"), summary.tldr if summary else None, _now(),
                ),
            )
            if "notes" in meta:
                con.execute("UPDATE meetings SET notes=? WHERE id=?", (meta["notes"], mid))
            if meta.get("status") not in ("recording", "transcribing", "summarizing") and con.execute(
                "SELECT 1 FROM jobs WHERE meeting_id=? AND status IN ('queued','running')", (mid,)
            ).fetchone():
                con.execute("UPDATE meetings SET status='queued' WHERE id=?", (mid,))

            con.execute("DELETE FROM utterances WHERE meeting_id=?", (mid,))
            con.execute("DELETE FROM utterances_fts WHERE meeting_id=?", (mid,))
            con.executemany(
                "INSERT INTO utterances (meeting_id, idx, start, end, speaker, text) VALUES (?,?,?,?,?,?)",
                [(mid, i, u.start, u.end, u.speaker, u.text) for i, u in enumerate(utterances)],
            )
            con.executemany(
                "INSERT INTO utterances_fts (text, meeting_id, idx) VALUES (?,?,?)",
                [(u.text, mid, i) for i, u in enumerate(utterances)],
            )

            con.execute("DELETE FROM speakers WHERE meeting_id=?", (mid,))
            con.executemany("INSERT INTO speakers (meeting_id, label, name) VALUES (?,?,?)",
                            [(mid, k, v) for k, v in names.items()])

            if summary is None:
                con.execute("DELETE FROM summaries WHERE meeting_id=?", (mid,))
                con.execute("DELETE FROM action_items WHERE meeting_id=?", (mid,))
            else:
                con.execute(
                    "INSERT INTO summaries (meeting_id, json, updated_at) VALUES (?,?,?) "
                    "ON CONFLICT(meeting_id) DO UPDATE SET json=excluded.json, updated_at=excluded.updated_at",
                    (mid, summary.model_dump_json(), _now()),
                )
                self._replace_action_items(con, mid, summary)
        return mid

    def _replace_action_items(self, con, mid: str, summary: MeetingSummary) -> None:
        # Compare with speaker names applied, so "Speaker 2 sends X" matches "Sarah sends X".
        names = {r["label"]: r["name"] for r in
                 con.execute("SELECT label, name FROM speakers WHERE meeting_id=?", (mid,))}
        old = con.execute("SELECT task, owner, done_at FROM action_items WHERE meeting_id=? AND done=1",
                          (mid,)).fetchall()
        done_tasks = [(_norm_task(apply_names(r["task"], names)), apply_names(r["owner"], names), r["done_at"])
                      for r in old]
        con.execute("DELETE FROM action_items WHERE meeting_id=?", (mid,))
        for pos, a in enumerate(summary.action_items):
            key = _norm_task(apply_names(a.task, names))
            owner = apply_names(a.owner, names)
            done_at = next((d for t, o, d in done_tasks if _same_task(t, key, o, owner)), None)
            con.execute(
                """INSERT INTO action_items (meeting_id, position, task, owner, due, priority, timestamp, done, done_at)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                (mid, pos, a.task, a.owner, a.due, a.priority, a.timestamp, int(done_at is not None), done_at),
            )

    def reindex(self) -> dict[str, int]:
        """Sync the database with the meeting folders on disk."""
        on_disk = {d.name: d for d in self.meetings_dir.iterdir() if d.is_dir()} if self.meetings_dir.exists() else {}
        with self.db.connect() as con:
            in_db = {r["id"] for r in con.execute("SELECT id FROM meetings")}
            for gone in in_db - on_disk.keys():
                self._delete_rows(con, gone)
        for d in on_disk.values():
            self.ingest(d)
        return {"indexed": len(on_disk), "removed": len(in_db - on_disk.keys())}

    def ingest_new(self) -> int:
        """Index folders not yet in the database (cheap; run at startup)."""
        if not self.meetings_dir.exists():
            return 0
        with self.db.connect() as con:
            known = {r["id"] for r in con.execute("SELECT id FROM meetings")}
        new = [d for d in self.meetings_dir.iterdir() if d.is_dir() and d.name not in known]
        for d in new:
            self.ingest(d)
        return len(new)

    # ------------------------------------------------------------------ meetings
    def list_meetings(self, query: str | None = None, status: str | None = None, limit: int = 500) -> list[dict]:
        sql = """SELECT m.*,
                   (SELECT COUNT(*) FROM action_items a WHERE a.meeting_id=m.id AND a.done=0) AS open_tasks
                 FROM meetings m WHERE 1=1"""
        args: list = []
        if status:
            sql += " AND m.status=?"
            args.append(status)
        if query:
            sql += """ AND (m.title LIKE ? OR m.tldr LIKE ? OR m.notes LIKE ? OR m.id IN
                         (SELECT meeting_id FROM utterances_fts WHERE utterances_fts MATCH ?))"""
            like = f"%{query}%"
            args += [like, like, like, _fts_query(query)]
        sql += " ORDER BY m.started_at DESC, m.id DESC LIMIT ?"
        args.append(limit)
        with self.db.connect() as con:
            return [dict(r) for r in con.execute(sql, args)]

    def get_meeting(self, meeting_id: str) -> dict | None:
        rows = [m for m in self.list_meetings_by_ids([meeting_id])]
        return rows[0] if rows else None

    def list_meetings_by_ids(self, ids: list[str]) -> list[dict]:
        with self.db.connect() as con:
            q = ",".join("?" * len(ids))
            return [dict(r) for r in con.execute(
                f"""SELECT m.*, (SELECT COUNT(*) FROM action_items a WHERE a.meeting_id=m.id AND a.done=0)
                       AS open_tasks FROM meetings m WHERE m.id IN ({q})""", ids)]

    def resolve(self, ref: str) -> str:
        """Meeting id from an id, folder path, unique id prefix/substring, or 'last'."""
        p = Path(ref)
        if p.is_dir() and p.parent.resolve() == self.meetings_dir.resolve():
            return p.name
        with self.db.connect() as con:
            if ref == "last":
                r = con.execute("SELECT id FROM meetings ORDER BY started_at DESC, id DESC LIMIT 1").fetchone()
                if r:
                    return r["id"]
                raise KeyError("No meetings yet")
            if con.execute("SELECT 1 FROM meetings WHERE id=?", (ref,)).fetchone():
                return ref
            hits = [r["id"] for r in con.execute("SELECT id FROM meetings WHERE id LIKE ?", (f"%{ref}%",))]
        if len(hits) == 1:
            return hits[0]
        raise KeyError(f"No unique meeting matches {ref!r}" + (f": {hits[:5]}" if hits else ""))

    def set_status(self, meeting_id: str, status: str, error: str | None = None) -> None:
        with self.db.connect() as con:
            con.execute("UPDATE meetings SET status=?, error=?, updated_at=? WHERE id=?",
                        (status, error, _now(), meeting_id))

    def set_title(self, meeting_id: str, title: str) -> None:
        write_meta(self.folder(meeting_id), title=title, title_locked=True)
        render_outputs(self.folder(meeting_id))
        with self.db.connect() as con:
            con.execute("UPDATE meetings SET title=?, updated_at=? WHERE id=?", (title, _now(), meeting_id))

    def set_notes(self, meeting_id: str, notes: str) -> None:
        write_meta(self.folder(meeting_id), notes=notes)
        with self.db.connect() as con:
            con.execute("UPDATE meetings SET notes=?, updated_at=? WHERE id=?", (notes, _now(), meeting_id))

    def delete_meeting(self, meeting_id: str, delete_files: bool = True) -> None:
        with self.db.connect() as con:
            self._delete_rows(con, meeting_id)
        if delete_files and self.folder(meeting_id).is_dir():
            shutil.rmtree(self.folder(meeting_id))

    @staticmethod
    def _delete_rows(con, meeting_id: str) -> None:
        con.execute("DELETE FROM utterances_fts WHERE meeting_id=?", (meeting_id,))
        con.execute("DELETE FROM jobs WHERE meeting_id=? AND status IN ('queued')", (meeting_id,))
        con.execute("DELETE FROM meetings WHERE id=?", (meeting_id,))  # cascades

    # ------------------------------------------------------------------ transcript / summary
    def speaker_names(self, meeting_id: str) -> dict[str, str]:
        with self.db.connect() as con:
            return {r["label"]: r["name"] for r in
                    con.execute("SELECT label, name FROM speakers WHERE meeting_id=?", (meeting_id,))}

    def speakers(self, meeting_id: str) -> list[dict]:
        """Every speaker label in the transcript, with its display name and talk time."""
        names = self.speaker_names(meeting_id)
        with self.db.connect() as con:
            rows = con.execute(
                "SELECT speaker, SUM(end-start) AS seconds, COUNT(*) AS turns FROM utterances "
                "WHERE meeting_id=? GROUP BY speaker ORDER BY MIN(start)", (meeting_id,)
            ).fetchall()
        return [{"label": r["speaker"], "name": names.get(r["speaker"], r["speaker"]),
                 "seconds": round(r["seconds"], 1), "turns": r["turns"]} for r in rows]

    def speaker_sample(self, meeting_id: str, label: str) -> float | None:
        """Start time of a representative clip for a speaker (their first longer turn)."""
        with self.db.connect() as con:
            r = con.execute(
                "SELECT start FROM utterances WHERE meeting_id=? AND speaker=? "
                "ORDER BY (end - start >= 3) DESC, start LIMIT 1", (meeting_id, label),
            ).fetchone()
        return r["start"] if r else None

    def rename_speaker(self, meeting_id: str, label: str, name: str) -> None:
        folder = self.folder(meeting_id)
        names = load_names(folder)
        if name.strip() and name.strip() != label:
            names[label] = name.strip()
        else:
            names.pop(label, None)
        save_names(folder, names)
        render_outputs(folder)
        with self.db.connect() as con:
            con.execute("DELETE FROM speakers WHERE meeting_id=?", (meeting_id,))
            con.executemany("INSERT INTO speakers (meeting_id, label, name) VALUES (?,?,?)",
                            [(meeting_id, k, v) for k, v in load_names(folder).items()])

    def transcript_count(self, meeting_id: str) -> int:
        with self.db.connect() as con:
            return con.execute("SELECT COUNT(*) FROM utterances WHERE meeting_id=?", (meeting_id,)).fetchone()[0]

    def transcript(self, meeting_id: str) -> list[Utterance]:
        with self.db.connect() as con:
            rows = con.execute("SELECT start, end, speaker, text FROM utterances WHERE meeting_id=? ORDER BY idx",
                               (meeting_id,)).fetchall()
        return name_utterances([Utterance(**dict(r)) for r in rows], self.speaker_names(meeting_id))

    def summary(self, meeting_id: str) -> MeetingSummary | None:
        with self.db.connect() as con:
            r = con.execute("SELECT json FROM summaries WHERE meeting_id=?", (meeting_id,)).fetchone()
        if r is None:
            return None
        return name_summary(MeetingSummary.model_validate_json(r["json"]), self.speaker_names(meeting_id))

    # ------------------------------------------------------------------ action items
    def action_items(self, meeting_id: str | None = None, open_only: bool = False,
                     owner: str | None = None) -> list[dict]:
        sql = """SELECT a.*, m.title AS meeting_title, m.started_at AS meeting_started_at
                 FROM action_items a JOIN meetings m ON m.id = a.meeting_id WHERE 1=1"""
        args: list = []
        if meeting_id:
            sql += " AND a.meeting_id=?"
            args.append(meeting_id)
        if open_only:
            sql += " AND a.done=0"
        sql += " ORDER BY m.started_at DESC, a.position"
        with self.db.connect() as con:
            rows = [dict(r) for r in con.execute(sql, args)]
            all_names: dict[str, dict[str, str]] = {}
            for r in con.execute("SELECT meeting_id, label, name FROM speakers"):
                all_names.setdefault(r["meeting_id"], {})[r["label"]] = r["name"]
        for r in rows:
            names = all_names.get(r["meeting_id"], {})
            r["owner"] = apply_names(r["owner"], names)
            r["task"] = apply_names(r["task"], names)
        if owner:
            o = owner.lower()
            rows = [r for r in rows if r["owner"] and o in r["owner"].lower()]
        return rows

    def set_done(self, item_id: int, done: bool = True) -> None:
        with self.db.connect() as con:
            n = con.execute("UPDATE action_items SET done=?, done_at=? WHERE id=?",
                            (int(done), _now() if done else None, item_id)).rowcount
        if not n:
            raise KeyError(f"No action item {item_id}")

    # ------------------------------------------------------------------ search
    def search(self, query: str, limit: int = 50, mark: tuple[str, str] = ("[", "]")) -> list[SearchHit]:
        with self.db.connect() as con:
            rows = con.execute(
                """SELECT f.meeting_id, CAST(f.idx AS INTEGER) AS idx,
                          snippet(utterances_fts, 0, ?, ?, '…', 12) AS snip,
                          u.start, u.speaker, m.title, m.started_at
                   FROM utterances_fts f
                   JOIN utterances u ON u.meeting_id = f.meeting_id AND u.idx = CAST(f.idx AS INTEGER)
                   JOIN meetings m ON m.id = f.meeting_id
                   WHERE utterances_fts MATCH ?
                   ORDER BY m.started_at DESC, u.start LIMIT ?""",
                (*mark, _fts_query(query), limit),
            ).fetchall()
            all_names: dict[str, dict[str, str]] = {}
            for r in con.execute("SELECT meeting_id, label, name FROM speakers"):
                all_names.setdefault(r["meeting_id"], {})[r["label"]] = r["name"]
        return [
            SearchHit(r["meeting_id"], r["title"] or r["meeting_id"], r["started_at"], r["start"],
                      all_names.get(r["meeting_id"], {}).get(r["speaker"], r["speaker"]), r["snip"])
            for r in rows
        ]


def _fts_query(text: str) -> str:
    """Turn free text into a safe FTS5 query: every word must match (prefix match on each)."""
    words = ["".join(c for c in w if c.isalnum()) for w in text.split()]
    return " ".join(f'"{w}"*' for w in words if w) or '""'

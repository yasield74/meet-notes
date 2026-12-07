"""Export a meeting: Markdown, Word (.docx) or a follow-up email.

Everything uses the current speaker names and the done ticks from the app.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

from .llm.summarizer import fmt_ts
from .speakers import name_summary, name_utterances
from .storage.repository import Repository

_UNNAMED = re.compile(r"^Speaker \d+$")


@dataclass
class MeetingDoc:
    """Everything an export needs, with names applied."""
    title: str
    when: str               # "Monday, December 7, 2026 · 10:00 · 42 min"
    date: str               # "2026-12-07"
    participants: list[str]
    summary: object | None  # MeetingSummary
    done: list[bool]        # per action item, in order
    notes: str
    utterances: list


def load_doc(repo: Repository, mid: str) -> MeetingDoc:
    m = repo.get_meeting(mid)
    if m is None:
        raise KeyError(mid)
    names = repo.speaker_names(mid)
    summary = repo.summary(mid)
    if summary is not None:
        summary = name_summary(summary, names)
    done = [bool(a["done"]) for a in repo.action_items(meeting_id=mid)]
    speakers = [s["name"] for s in repo.speakers(mid)]
    named = [s for s in speakers if not _UNNAMED.match(s)]
    unnamed = len(speakers) - len(named)
    participants = named + ([f"{unnamed} other{'s' if unnamed > 1 else ''}"] if unnamed else [])
    when, date = "", ""
    if m.get("started_at"):
        try:
            dt = datetime.fromisoformat(m["started_at"])
            when, date = f"{dt:%A, %B} {dt.day}, {dt.year} · {dt:%H:%M}", f"{dt:%Y-%m-%d}"
        except ValueError:
            when = date = m["started_at"][:10]
    if m.get("duration_sec"):
        when += f" · {max(1, round(m['duration_sec'] / 60))} min"
    return MeetingDoc(m.get("title") or mid, when.strip(" ·"), date, participants, summary, done,
                      m.get("notes") or "", name_utterances(repo.transcript(mid), names))


def _action_line(a, done: bool) -> str:
    bits = [a.owner or "Unassigned"]
    if a.due:
        bits.append(f"due {a.due}")
    if a.priority != "medium":
        bits.append(f"{a.priority} priority")
    return f"{a.task} ({', '.join(bits)})"


def _sections(s) -> list[tuple[str, list[str]]]:
    return [("Key points", s.key_points), ("Decisions", s.decisions), ("Open questions", s.open_questions),
            ("Next meeting topics", s.next_meeting_topics), ("Risks / blockers", s.risks_blockers)]


# ---------------------------------------------------------------- Markdown
def to_markdown(doc: MeetingDoc, transcript: bool = True) -> str:
    out = [f"# {doc.title}", ""]
    if doc.when:
        out.append(f"*{doc.when}*  ")
    if doc.participants:
        out.append(f"**Participants:** {', '.join(doc.participants)}")
    out.append("")
    s = doc.summary
    if s is not None:
        out += ["## Summary", s.tldr, ""]
        for title, items in _sections(s)[:2]:
            if items:
                out += [f"## {title}", *[f"- {i}" for i in items], ""]
        if s.action_items:
            out.append("## Action items")
            for a, d in zip(s.action_items, doc.done + [False] * len(s.action_items)):
                ts = f" `[{a.timestamp}]`" if a.timestamp else ""
                out.append(f"- [{'x' if d else ' '}] {_action_line(a, d)}{ts}")
            out.append("")
        for title, items in _sections(s)[2:]:
            if items:
                out += [f"## {title}", *[f"- {i}" for i in items], ""]
    if doc.notes.strip():
        out += ["## My notes", doc.notes.strip(), ""]
    if transcript and doc.utterances:
        out.append("## Transcript")
        out += [f"**[{fmt_ts(u.start)}] {u.speaker}:** {u.text}  " for u in doc.utterances]
        out.append("")
    return "\n".join(out).rstrip() + "\n"


# ---------------------------------------------------------------- Word
def to_docx(doc: MeetingDoc, path: Path, transcript: bool = True) -> Path:
    from docx import Document
    from docx.shared import Pt, RGBColor

    d = Document()
    d.core_properties.title = doc.title
    d.add_heading(doc.title, level=0)
    meta = d.add_paragraph()
    if doc.when:
        r = meta.add_run(doc.when)
        r.italic = True
    if doc.participants:
        meta.add_run("\nParticipants: ").bold = True
        meta.add_run(", ".join(doc.participants))

    s = doc.summary
    if s is not None:
        d.add_heading("Summary", level=1)
        d.add_paragraph(s.tldr)
        for title, items in _sections(s)[:2]:
            if items:
                d.add_heading(title, level=1)
                for i in items:
                    d.add_paragraph(i, style="List Bullet")
        if s.action_items:
            d.add_heading("Action items", level=1)
            table = d.add_table(rows=1, cols=5)
            table.style = "Light Grid Accent 1"
            for cell, text in zip(table.rows[0].cells, ("Done", "Task", "Owner", "Due", "Priority")):
                cell.text = text
            for a, done in zip(s.action_items, doc.done + [False] * len(s.action_items)):
                row = table.add_row().cells
                for cell, text in zip(row, ("☑" if done else "☐", a.task, a.owner or "Unassigned",
                                            a.due or "", a.priority)):
                    cell.text = text
        for title, items in _sections(s)[2:]:
            if items:
                d.add_heading(title, level=1)
                for i in items:
                    d.add_paragraph(i, style="List Bullet")
    if doc.notes.strip():
        d.add_heading("My notes", level=1)
        for line in doc.notes.strip().splitlines():
            d.add_paragraph(line)
    if transcript and doc.utterances:
        d.add_page_break()
        d.add_heading("Transcript", level=1)
        grey = RGBColor(0x80, 0x80, 0x80)
        for u in doc.utterances:
            p = d.add_paragraph()
            p.paragraph_format.space_after = Pt(4)
            ts = p.add_run(f"[{fmt_ts(u.start)}] ")
            ts.font.color.rgb = grey
            ts.font.size = Pt(9)
            p.add_run(f"{u.speaker}: ").bold = True
            p.add_run(u.text)
    path = Path(path)
    d.save(str(path))
    return path


# ---------------------------------------------------------------- follow-up email
@dataclass
class Email:
    subject: str
    text: str
    html: str

    def mailto(self, to: str = "") -> str:
        # mailto bodies are plain text; keep under the ~2000 characters most mail apps accept
        body = self.text if len(self.text) < 1800 else self.text[:1750].rsplit("\n", 1)[0] + "\n…"
        return f"mailto:{quote(to)}?subject={quote(self.subject)}&body={quote(body)}"


def followup_email(doc: MeetingDoc, sender: str = "") -> Email:
    s = doc.summary
    subject = f"Follow-up: {doc.title}" + (f" ({doc.date})" if doc.date else "")
    text = ["Hi all,", "", "Thanks for joining. Here's a summary of what we covered and agreed."]
    h = ["<p>Hi all,</p>", "<p>Thanks for joining. Here's a summary of what we covered and agreed.</p>"]

    def block(title: str, items: list[str]) -> None:
        if items:
            text.extend(["", f"{title}:"] + [f"• {i}" for i in items])
            h.append(f"<p><b>{html.escape(title)}</b></p><ul>"
                     + "".join(f"<li>{html.escape(i)}</li>" for i in items) + "</ul>")

    if s is not None:
        text += ["", s.tldr]
        h.append(f"<p>{html.escape(s.tldr)}</p>")
        block("Decisions", s.decisions)
        open_items = [a for a, d in zip(s.action_items, doc.done + [False] * len(s.action_items)) if not d]
        block("Action items", [_action_line(a, False) for a in open_items])
        block("Open questions", s.open_questions)
        block("Next time", s.next_meeting_topics)
    text += ["", "Let me know if I missed or misunderstood anything.", "", "Thanks,"] + ([sender] if sender else [])
    h.append("<p>Let me know if I missed or misunderstood anything.</p><p>Thanks,"
             + (f"<br>{html.escape(sender)}" if sender else "") + "</p>")
    return Email(subject, "\n".join(text), "\n".join(h))


def safe_filename(title: str) -> str:
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", title).strip(" .")
    return (name or "meeting")[:80]

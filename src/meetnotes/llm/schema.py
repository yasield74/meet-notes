"""Structured meeting summary returned by the local LLM."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator

_EMPTY = {"", "null", "none", "n/a", "na", "unknown", "tbd", "unassigned", "-"}


class ActionItem(BaseModel):
    task: str = Field(description="Short imperative phrase, without owner or deadline")
    owner: str | None = Field(None, description="Person responsible, as named in the meeting, or null")
    due: str | None = Field(None, description="Deadline as stated (e.g. 'Friday', '2026-12-10'), or null")
    priority: Literal["high", "medium", "low"] = "medium"
    timestamp: str | None = Field(None, description="hh:mm:ss where it was agreed, copied from the transcript")

    @field_validator("owner", "due", "timestamp", mode="before")
    @classmethod
    def _empty_to_none(cls, v):
        # small models sometimes write the string "null" instead of null
        return None if isinstance(v, str) and v.strip().lower() in _EMPTY else v


class MeetingSummary(BaseModel):
    title: str = Field(description="Short descriptive meeting title")
    tldr: str = Field(description="2-4 sentence summary")
    key_points: list[str] = []
    decisions: list[str] = []
    action_items: list[ActionItem] = []
    open_questions: list[str] = []
    next_meeting_topics: list[str] = []
    risks_blockers: list[str] = []


def to_markdown(s: MeetingSummary, meta: dict | None = None) -> str:
    meta = meta or {}
    lines = [f"# {s.title}", ""]
    if meta.get("started_at"):
        dur = meta.get("duration_sec")
        lines.append(f"*{meta['started_at'].replace('T', ' ')}" + (f" · {int(dur // 60)} min*" if dur else "*"))
        lines.append("")
    lines += ["## Summary", s.tldr, ""]

    def section(title: str, items: list[str]) -> None:
        if items:
            lines.append(f"## {title}")
            lines.extend(f"- {i}" for i in items)
            lines.append("")

    section("Key points", s.key_points)
    section("Decisions", s.decisions)
    if s.action_items:
        lines.append("## Action items")
        for a in s.action_items:
            bits = [f"**{a.owner}**" if a.owner else "**Unassigned**"]
            if a.due:
                bits.append(f"due {a.due}")
            if a.priority != "medium":
                bits.append(f"{a.priority} priority")
            ts = f" `[{a.timestamp}]`" if a.timestamp else ""
            lines.append(f"- [ ] {a.task} ({', '.join(bits)}){ts}")
        lines.append("")
    section("Open questions", s.open_questions)
    section("Next meeting topics", s.next_meeting_topics)
    section("Risks / blockers", s.risks_blockers)
    return "\n".join(lines).rstrip() + "\n"

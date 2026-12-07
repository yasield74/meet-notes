"""Speaker renames ("Speaker 2" -> "Maria"), stored per meeting in speakers.json.

Transcripts and summaries keep the raw labels; names are applied when
rendering and before (re-)summarizing, so a rename never needs reprocessing.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from .diarize.align import Utterance
from .llm.schema import MeetingSummary

FILE = "speakers.json"


def load_names(meeting_dir: Path) -> dict[str, str]:
    p = Path(meeting_dir) / FILE
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def save_names(meeting_dir: Path, names: dict[str, str]) -> None:
    p = Path(meeting_dir) / FILE
    names = {k: v for k, v in names.items() if v and v != k}
    if names:
        p.write_text(json.dumps(names, indent=2), encoding="utf-8")
    elif p.exists():
        p.unlink()


def _pattern(names: dict[str, str]) -> re.Pattern | None:
    if not names:
        return None
    labels = sorted(names, key=len, reverse=True)  # "Speaker 10" before "Speaker 1"
    return re.compile(r"(?<!\w)(" + "|".join(re.escape(lbl) for lbl in labels) + r")(?!\w)")


def apply_names(text: str | None, names: dict[str, str]) -> str | None:
    pat = _pattern(names)
    if text is None or pat is None:
        return text
    return pat.sub(lambda m: names[m.group(1)], text)


def name_utterances(utterances: list[Utterance], names: dict[str, str]) -> list[Utterance]:
    return [u.model_copy(update={"speaker": names.get(u.speaker, u.speaker)}) for u in utterances]


def name_summary(summary: MeetingSummary, names: dict[str, str]) -> MeetingSummary:
    if not names:
        return summary
    data = summary.model_dump()

    def walk(v):
        if isinstance(v, str):
            return apply_names(v, names)
        if isinstance(v, list):
            return [walk(x) for x in v]
        if isinstance(v, dict):
            return {k: walk(x) for k, x in v.items()}
        return v

    return MeetingSummary.model_validate(walk(data))

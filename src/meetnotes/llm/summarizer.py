"""Summarize a transcript with a local Ollama model (map-reduce for long meetings)."""

from __future__ import annotations

import json
from importlib import resources
from typing import Callable

from ..config import Settings
from ..diarize.align import Utterance
from .schema import MeetingSummary

StatusFn = Callable[[str], None]
CHARS_PER_TOKEN = 3.5          # conservative estimate for English
RESERVED_TOKENS = 6000         # prompt + JSON output headroom


def fmt_ts(seconds: float) -> str:
    s = int(seconds)
    return f"{s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}"


def transcript_text(utterances: list[Utterance]) -> str:
    return "\n".join(f"[{fmt_ts(u.start)}] {u.speaker}: {u.text}" for u in utterances)


def load_prompt(name: str, settings: Settings) -> str:
    custom = settings.data_dir / "prompts" / f"{name}.md"
    if custom.exists():
        text = custom.read_text(encoding="utf-8")
    else:
        text = resources.files("meetnotes.llm.prompts").joinpath(f"{name}.md").read_text(encoding="utf-8")
    return text.replace("{my_name}", settings.my_name)


def chunk_utterances(utterances: list[Utterance], max_chars: int, max_seconds: float) -> list[list[Utterance]]:
    chunks: list[list[Utterance]] = []
    cur: list[Utterance] = []
    cur_chars = 0
    for u in utterances:
        line_len = len(u.text) + len(u.speaker) + 14
        too_long = cur and (cur_chars + line_len > max_chars or u.start - cur[0].start > max_seconds)
        if too_long:
            chunks.append(cur)
            cur, cur_chars = [], 0
        cur.append(u)
        cur_chars += line_len
    if cur:
        chunks.append(cur)
    return chunks


class Summarizer:
    def __init__(self, settings: Settings):
        import ollama

        self.settings = settings
        self.client = ollama.Client(host=settings.ollama_host)

    def _num_ctx(self, chars: int) -> int:
        """Smallest context (multiple of 4096) that fits the prompt.

        A large fixed context wastes VRAM on the KV cache; on a 16 GB card that
        can spill into system RAM and slow generation down 5-10x.
        """
        needed = int(chars / CHARS_PER_TOKEN) + RESERVED_TOKENS
        return min(self.settings.llm_max_ctx, max(8192, -(-needed // 4096) * 4096))

    def _chat(self, system: str, user: str) -> MeetingSummary:
        resp = self.client.chat(
            model=self.settings.llm_model,
            messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
            format=MeetingSummary.model_json_schema(),
            options={"num_ctx": self._num_ctx(len(system) + len(user)), "temperature": self.settings.llm_temperature},
            think=self.settings.llm_think,
        )
        return MeetingSummary.model_validate_json(resp.message.content)

    def summarize(self, utterances: list[Utterance], status: StatusFn | None = None) -> MeetingSummary:
        status = status or (lambda _m: None)
        system = load_prompt(self.settings.prompt_template, self.settings)
        budget_chars = int((self.settings.llm_max_ctx - RESERVED_TOKENS) * CHARS_PER_TOKEN)
        full = transcript_text(utterances)

        if len(full) <= budget_chars:
            status("Summarizing transcript")
            return self._chat(system, f"Transcript:\n\n{full}")

        chunks = chunk_utterances(utterances, budget_chars, self.settings.chunk_minutes * 60)
        partials: list[MeetingSummary] = []
        for i, chunk in enumerate(chunks, 1):
            status(f"Summarizing part {i}/{len(chunks)}")
            partials.append(
                self._chat(
                    system,
                    f"This is part {i} of {len(chunks)} of a longer meeting.\n\nTranscript:\n\n{transcript_text(chunk)}",
                )
            )
        status("Merging partial summaries")
        merged_input = json.dumps([p.model_dump() for p in partials], indent=1)
        return self._chat(load_prompt("merge", self.settings), merged_input)

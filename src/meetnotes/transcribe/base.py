"""Transcription data model and backend factory."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Callable

import numpy as np
from pydantic import BaseModel

from ..config import Settings

ProgressFn = Callable[[float], None]  # fraction 0..1


class Word(BaseModel):
    start: float
    end: float
    text: str
    prob: float = 1.0


class Segment(BaseModel):
    start: float
    end: float
    text: str
    words: list[Word] = []
    speaker: str | None = None


class Transcriber(ABC):
    @abstractmethod
    def transcribe(
        self, audio: np.ndarray, initial_prompt: str | None = None, progress: ProgressFn | None = None
    ) -> list[Segment]: ...

    def unload(self) -> None:
        """Free model memory (so the LLM gets the GPU)."""


def make_transcriber(settings: Settings) -> Transcriber:
    if settings.whisper_backend == "mlx":
        from .mlx_backend import MlxWhisperTranscriber

        return MlxWhisperTranscriber(settings)
    from .faster_whisper_backend import FasterWhisperTranscriber

    return FasterWhisperTranscriber(settings)

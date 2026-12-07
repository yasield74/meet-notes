"""Whisper via mlx-whisper (Apple Silicon, Metal accelerated)."""

from __future__ import annotations

import numpy as np

from ..config import Settings
from .base import ProgressFn, Segment, Transcriber, Word

MLX_MODELS = {
    "large-v3-turbo": "mlx-community/whisper-large-v3-turbo",
    "large-v3": "mlx-community/whisper-large-v3-mlx",
    "small.en": "mlx-community/whisper-small.en-mlx",
}


class MlxWhisperTranscriber(Transcriber):
    def __init__(self, settings: Settings):
        self.settings = settings
        self.repo = MLX_MODELS.get(settings.whisper_model, settings.whisper_model)

    def transcribe(
        self, audio: np.ndarray, initial_prompt: str | None = None, progress: ProgressFn | None = None
    ) -> list[Segment]:
        import mlx_whisper

        result = mlx_whisper.transcribe(
            audio,
            path_or_hf_repo=self.repo,
            language=self.settings.language or None,
            word_timestamps=True,
            initial_prompt=initial_prompt,
            condition_on_previous_text=False,
        )
        out = []
        for s in result["segments"]:
            words = [
                Word(start=w["start"], end=w["end"], text=w["word"], prob=w.get("probability", 1.0))
                for w in s.get("words", [])
            ]
            out.append(Segment(start=s["start"], end=s["end"], text=s["text"].strip(), words=words))
        if progress:
            progress(1.0)
        return out

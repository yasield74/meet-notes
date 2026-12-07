"""Whisper via mlx-whisper (Apple Silicon, Metal accelerated).

mlx-whisper has no built-in voice-activity filter, and Whisper invents text in long
silences ("Thank you.", "Subtitles by..."). So the audio is first split with the same
Silero VAD faster-whisper uses, and only the speech is transcribed, in windows of up to
a few minutes. This also gives real progress reporting.
"""

from __future__ import annotations

import gc
import inspect

import numpy as np

from ..config import Settings
from .base import ProgressFn, Segment, Transcriber, Word

SAMPLE_RATE = 16000
MLX_MODELS = {
    "large-v3-turbo": "mlx-community/whisper-large-v3-turbo",
    "large-v3": "mlx-community/whisper-large-v3-mlx",
    "distil-large-v3": "mlx-community/distil-whisper-large-v3",
    "medium.en": "mlx-community/whisper-medium.en-mlx",
    "small.en": "mlx-community/whisper-small.en-mlx",
    "base.en": "mlx-community/whisper-base.en-mlx",
}
JOIN_GAP = 2.0          # speech regions closer than this are transcribed together
MAX_WINDOW = 240.0      # seconds of audio per mlx_whisper call
EDGE_PAD = 0.2


def speech_windows(regions: list[tuple[float, float]], duration: float,
                   join_gap: float = JOIN_GAP, max_window: float = MAX_WINDOW) -> list[tuple[float, float]]:
    """Group VAD speech regions (seconds) into windows to transcribe, skipping long silences."""
    windows: list[list[float]] = []
    for start, end in regions:
        if windows and start - windows[-1][1] <= join_gap and end - windows[-1][0] <= max_window:
            windows[-1][1] = end
        else:
            windows.append([start, end])
    return [(max(0.0, s - EDGE_PAD), min(duration, e + EDGE_PAD)) for s, e in windows]


class MlxWhisperTranscriber(Transcriber):
    def __init__(self, settings: Settings):
        import mlx_whisper  # fail early with a clear ImportError on unsupported machines

        self._mlx_whisper = mlx_whisper
        self.settings = settings
        self.repo = MLX_MODELS.get(settings.whisper_model, settings.whisper_model)
        params = inspect.signature(mlx_whisper.transcribe).parameters
        self._extra = {}
        if "hallucination_silence_threshold" in params:  # newer mlx-whisper: skip silent stretches in a window
            self._extra["hallucination_silence_threshold"] = 2.0

    def transcribe(
        self, audio: np.ndarray, initial_prompt: str | None = None, progress: ProgressFn | None = None
    ) -> list[Segment]:
        from ..audio.io import speech_regions

        duration = len(audio) / SAMPLE_RATE
        windows = speech_windows(speech_regions(audio), duration)
        total = sum(e - s for s, e in windows) or 1.0
        done = 0.0
        out: list[Segment] = []
        for w_start, w_end in windows:
            clip = audio[int(w_start * SAMPLE_RATE): int(w_end * SAMPLE_RATE)]
            result = self._mlx_whisper.transcribe(
                clip.astype(np.float32, copy=False),
                path_or_hf_repo=self.repo,
                language=self.settings.language or None,
                word_timestamps=True,
                initial_prompt=initial_prompt,
                condition_on_previous_text=False,  # reduces hallucination loops
                verbose=None,
                **self._extra,
            )
            for s in result.get("segments", []):
                text = s.get("text", "").strip()
                if not text:
                    continue
                words = [
                    Word(start=w["start"] + w_start, end=w["end"] + w_start, text=w["word"],
                         prob=w.get("probability", 1.0))
                    for w in s.get("words", [])
                ]
                out.append(Segment(start=s["start"] + w_start, end=s["end"] + w_start, text=text, words=words))
            done += w_end - w_start
            if progress:
                progress(min(done / total, 1.0))
        if progress:
            progress(1.0)
        return out

    def unload(self) -> None:
        try:  # mlx-whisper keeps the last model in a module-level holder
            from mlx_whisper.transcribe import ModelHolder

            ModelHolder.model = None
            ModelHolder.model_path = None
        except Exception:
            pass
        try:
            import mlx.core as mx

            (getattr(mx, "clear_cache", None) or mx.metal.clear_cache)()
        except Exception:
            pass
        gc.collect()

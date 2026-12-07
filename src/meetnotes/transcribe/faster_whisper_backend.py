"""Whisper via faster-whisper / CTranslate2 (CUDA on Windows/Linux, CPU elsewhere)."""

from __future__ import annotations

import gc
import os
import sys
from pathlib import Path

import numpy as np

from ..config import Settings
from .base import ProgressFn, Segment, Transcriber, Word


def _expose_torch_cuda_dlls() -> None:
    """CTranslate2 needs cuBLAS/cuDNN DLLs on Windows; the CUDA build of torch ships them."""
    if sys.platform != "win32":
        return
    try:
        import torch

        lib = Path(torch.__file__).parent / "lib"
        if lib.is_dir():
            os.add_dll_directory(str(lib))
            os.environ["PATH"] = str(lib) + os.pathsep + os.environ.get("PATH", "")
    except Exception:
        pass


def resolve_device(settings: Settings) -> tuple[str, str]:
    import ctranslate2

    device = settings.whisper_device
    if device == "auto":
        device = "cuda" if ctranslate2.get_cuda_device_count() > 0 else "cpu"
    compute = settings.whisper_compute_type
    if compute == "auto":
        compute = "float16" if device == "cuda" else "int8"
    return device, compute


class FasterWhisperTranscriber(Transcriber):
    def __init__(self, settings: Settings):
        _expose_torch_cuda_dlls()
        from faster_whisper import WhisperModel

        self.settings = settings
        self.device, self.compute_type = resolve_device(settings)
        self.model = WhisperModel(settings.whisper_model, device=self.device, compute_type=self.compute_type)

    def transcribe(
        self, audio: np.ndarray, initial_prompt: str | None = None, progress: ProgressFn | None = None
    ) -> list[Segment]:
        total = max(len(audio) / 16000, 1e-6)
        segments_iter, _info = self.model.transcribe(
            audio,
            language=self.settings.language or None,
            beam_size=5,
            word_timestamps=True,
            vad_filter=True,
            vad_parameters={"min_silence_duration_ms": 500},
            initial_prompt=initial_prompt,
            condition_on_previous_text=False,  # reduces hallucination loops in long meetings
        )
        out: list[Segment] = []
        for s in segments_iter:
            words = [Word(start=w.start, end=w.end, text=w.word, prob=w.probability) for w in (s.words or [])]
            out.append(Segment(start=s.start, end=s.end, text=s.text.strip(), words=words))
            if progress:
                progress(min(s.end / total, 1.0))
        if progress:
            progress(1.0)
        return out

    def unload(self) -> None:
        del self.model
        gc.collect()

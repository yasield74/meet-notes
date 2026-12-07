"""Speaker diarization with pyannote.audio (runs locally after a one-time model download)."""

from __future__ import annotations

import gc
import logging
import warnings
from dataclasses import dataclass

# Harmless noise from pyannote/torch on every run.
warnings.filterwarnings("ignore", message=".*TensorFloat-32.*")
warnings.filterwarnings("ignore", message=".*degrees of freedom is <= 0.*")
logging.getLogger("torch.utils.flop_counter").setLevel(logging.ERROR)

import numpy as np

from ..config import Settings


@dataclass
class Turn:
    start: float
    end: float
    speaker: str


class DiarizationUnavailable(RuntimeError):
    pass


class PyannoteDiarizer:
    def __init__(self, settings: Settings):
        import torch
        from pyannote.audio import Pipeline

        token = settings.resolved_hf_token()
        try:
            self.pipeline = Pipeline.from_pretrained(settings.diarization_model, token=token)
        except Exception as e:
            raise DiarizationUnavailable(
                f"Could not load {settings.diarization_model}: {e}\n"
                "First run needs a Hugging Face token (free): accept the model's terms at "
                f"https://huggingface.co/{settings.diarization_model} and set HF_TOKEN or "
                "'hf_token' in config.json. After the first download it runs offline."
            ) from e
        if self.pipeline is None:
            raise DiarizationUnavailable(
                f"Access to {settings.diarization_model} was refused; accept its terms on Hugging Face."
            )
        self.device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
        self.pipeline.to(self.device)

    def diarize(
        self,
        audio: np.ndarray,
        sample_rate: int = 16000,
        num_speakers: int | None = None,
        min_speakers: int | None = None,
        max_speakers: int | None = None,
    ) -> list[Turn]:
        import torch

        waveform = torch.from_numpy(np.ascontiguousarray(audio, dtype=np.float32))[None, :]
        out = self.pipeline(
            {"waveform": waveform, "sample_rate": sample_rate},
            num_speakers=num_speakers,
            min_speakers=min_speakers,
            max_speakers=max_speakers,
        )
        # pyannote 4 returns DiarizeOutput; 3.x returns an Annotation directly.
        annotation = getattr(out, "exclusive_speaker_diarization", None) or getattr(
            out, "speaker_diarization", out
        )
        return [
            Turn(float(seg.start), float(seg.end), str(label))
            for seg, _, label in annotation.itertracks(yield_label=True)
        ]

    def unload(self) -> None:
        import torch

        del self.pipeline
        gc.collect()
        if torch.cuda.is_available():
            torch.cuda.empty_cache()

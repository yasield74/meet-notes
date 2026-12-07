"""Decode any audio/video file to 16 kHz mono float32.

WAV/FLAC/OGG go through libsndfile + soxr (fast). Everything else (mp4, m4a,
mp3, webm...) is decoded with PyAV, so no separate ffmpeg install is needed.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np

SAMPLE_RATE = 16000
_SNDFILE_EXTS = {".wav", ".flac", ".ogg"}


def load_16k(path: str | Path) -> np.ndarray:
    path = Path(path)
    if path.suffix.lower() in _SNDFILE_EXTS:
        return _load_sndfile(path)
    return _load_av(path)


def _load_sndfile(path: Path) -> np.ndarray:
    import soundfile as sf
    import soxr

    audio, sr = sf.read(str(path), dtype="float32", always_2d=True)
    mono = audio.mean(axis=1)
    if sr != SAMPLE_RATE:
        mono = soxr.resample(mono, sr, SAMPLE_RATE, quality="HQ")
    return np.ascontiguousarray(mono, dtype=np.float32)


def _load_av(path: Path) -> np.ndarray:
    import av

    chunks: list[np.ndarray] = []
    with av.open(str(path)) as container:
        if not container.streams.audio:
            raise ValueError(f"No audio stream in {path}")
        stream = container.streams.audio[0]
        resampler = av.AudioResampler(format="flt", layout="mono", rate=SAMPLE_RATE)
        for frame in container.decode(stream):
            for out in resampler.resample(frame):
                chunks.append(out.to_ndarray().reshape(-1))
        for out in resampler.resample(None):  # flush
            chunks.append(out.to_ndarray().reshape(-1))
    return np.concatenate(chunks).astype(np.float32) if chunks else np.zeros(0, dtype=np.float32)


def rms(audio: np.ndarray) -> float:
    return float(np.sqrt(np.mean(audio**2))) if audio.size else 0.0


def speech_regions(audio: np.ndarray, pad: float = 0.15) -> list[tuple[float, float]]:
    """Speech regions in seconds, using the Silero VAD bundled with faster-whisper."""
    from faster_whisper.vad import VadOptions, get_speech_timestamps

    opts = VadOptions(min_silence_duration_ms=300, speech_pad_ms=int(pad * 1000))
    return [(r["start"] / SAMPLE_RATE, r["end"] / SAMPLE_RATE) for r in get_speech_timestamps(audio, opts)]

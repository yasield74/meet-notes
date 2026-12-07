"""Common interface for audio capture sources (mic, system loopback)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Callable

import numpy as np

# Called from the audio thread with float32 frames shaped (n_frames, channels).
FrameCallback = Callable[[np.ndarray], None]


class AudioSource(ABC):
    name: str
    samplerate: int
    channels: int

    @abstractmethod
    def start(self, callback: FrameCallback) -> None: ...

    @abstractmethod
    def stop(self) -> None: ...

    def describe(self) -> str:
        return f"{self.name} ({self.samplerate} Hz, {self.channels} ch)"

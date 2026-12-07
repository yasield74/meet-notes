"""Microphone capture via sounddevice (works on Windows and macOS)."""

from __future__ import annotations

import numpy as np
import sounddevice as sd

from .base import AudioSource, FrameCallback


def find_input_device(name_substring: str | None) -> int | None:
    if not name_substring:
        return None  # sounddevice default
    needle = name_substring.lower()
    apis = sd.query_hostapis()
    matches = [i for i, dev in enumerate(sd.query_devices())
               if dev["max_input_channels"] > 0 and needle in dev["name"].lower()]
    if not matches:
        raise RuntimeError(f"No input device matching {name_substring!r}")
    # the same mic appears once per host API on Windows; WASAPI is the one the UI lists
    exact = [i for i in matches if sd.query_devices(i)["name"].lower() == needle]
    for pool in (exact, matches):
        for i in pool:
            if apis[sd.query_devices(i)["hostapi"]]["name"] == "Windows WASAPI":
                return i
    return (exact or matches)[0]


class MicSource(AudioSource):
    def __init__(self, device: str | None = None):
        self._device = find_input_device(device)
        info = sd.query_devices(self._device, "input")
        self.name = info["name"]
        self.samplerate = int(info["default_samplerate"])
        self.channels = 1
        self._stream: sd.InputStream | None = None

    def start(self, callback: FrameCallback) -> None:
        def _cb(indata: np.ndarray, frames, time_info, status) -> None:
            callback(indata.copy())

        self._stream = sd.InputStream(
            device=self._device,
            samplerate=self.samplerate,
            channels=self.channels,
            dtype="float32",
            callback=_cb,
        )
        self._stream.start()

    def stop(self) -> None:
        if self._stream is not None:
            self._stream.stop()
            self._stream.close()
            self._stream = None

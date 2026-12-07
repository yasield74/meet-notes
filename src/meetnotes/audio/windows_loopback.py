"""System-audio capture on Windows using WASAPI loopback (PyAudioWPatch).

This records whatever is played through the output device, i.e. the other
participants of a Teams call. Note that WASAPI delivers *no packets* while
nothing is playing; the recorder pads those gaps with silence using wall-clock
time so the system track stays aligned with the mic track.
"""

from __future__ import annotations

import numpy as np

from .base import AudioSource, FrameCallback


class WindowsLoopbackSource(AudioSource):
    def __init__(self, device: str | None = None):
        import pyaudiowpatch as pyaudio

        self._pa = pyaudio.PyAudio()
        self._pyaudio = pyaudio
        self._info = self._find_loopback(device)
        self.name = self._info["name"]
        self.samplerate = int(self._info["defaultSampleRate"])
        self.channels = int(self._info["maxInputChannels"])
        self._stream = None

    def _find_loopback(self, device: str | None) -> dict:
        pa = self._pa
        if device:
            needle = device.lower()
            for lb in pa.get_loopback_device_info_generator():
                if needle in lb["name"].lower():
                    return lb
            raise RuntimeError(f"No loopback device matching {device!r}")

        wasapi = pa.get_host_api_info_by_type(self._pyaudio.paWASAPI)
        speakers = pa.get_device_info_by_index(wasapi["defaultOutputDevice"])
        if speakers.get("isLoopbackDevice"):
            return speakers
        for lb in pa.get_loopback_device_info_generator():
            if speakers["name"] in lb["name"]:
                return lb
        raise RuntimeError(
            f"Could not find a loopback device for default output {speakers['name']!r}"
        )

    def start(self, callback: FrameCallback) -> None:
        channels = self.channels

        def _cb(in_data, frame_count, time_info, status):
            frames = np.frombuffer(in_data, dtype=np.float32).reshape(-1, channels)
            callback(frames.copy())
            return (None, self._pyaudio.paContinue)

        self._stream = self._pa.open(
            format=self._pyaudio.paFloat32,
            channels=channels,
            rate=self.samplerate,
            input=True,
            input_device_index=self._info["index"],
            frames_per_buffer=1024,
            stream_callback=_cb,
        )
        self._stream.start_stream()

    def stop(self) -> None:
        if self._stream is not None:
            self._stream.stop_stream()
            self._stream.close()
            self._stream = None

    def __del__(self):
        try:
            self._pa.terminate()
        except Exception:
            pass


def list_loopback_devices() -> list[str]:
    import pyaudiowpatch as pyaudio

    pa = pyaudio.PyAudio()
    try:
        return [d["name"] for d in pa.get_loopback_device_info_generator()]
    finally:
        pa.terminate()

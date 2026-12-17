"""Device discovery and live level monitoring, used by the device pickers in the UI."""

from __future__ import annotations

import math
import threading
import time
from dataclasses import dataclass

import numpy as np

from ..config import IS_MAC, IS_WINDOWS
from .base import AudioSource

SILENCE_AFTER = 0.3  # loopback sends no packets during silence: treat a quiet stream as level 0


@dataclass
class DeviceList:
    microphones: list[str]
    system: list[str]          # loopback outputs (Windows) / apps and virtual devices (macOS)
    default_mic: str | None
    default_system: str | None
    problem: str | None = None  # why system audio can't be listed (e.g. macOS helper missing)


def rescan() -> None:
    """Forget sounddevice's cached device list so newly plugged devices show up."""
    import sounddevice as sd

    try:
        sd._terminate()
        sd._initialize()
    except Exception:
        pass


def list_devices(refresh: bool = False, saved_system: str | None = None, all_apps: bool = False) -> DeviceList:
    """On macOS only meeting apps and browsers are listed, plus `saved_system` if that app is
    running; `all_apps` lists every running app, including background helpers."""
    import sounddevice as sd

    if refresh:
        rescan()
    apis = sd.query_hostapis()
    preferred_api = "Windows WASAPI" if IS_WINDOWS else None
    mics: list[str] = []
    for d in sd.query_devices():
        if d["max_input_channels"] <= 0:
            continue
        if preferred_api and apis[d["hostapi"]]["name"] != preferred_api:
            continue
        if IS_MAC and _is_virtual(d["name"]):
            continue
        if d["name"] not in mics:
            mics.append(d["name"])
    default_mic = None
    try:
        default_mic = sd.query_devices(kind="input")["name"]
        if IS_WINDOWS:  # the default is reported through MME (truncated name): find the WASAPI twin
            default_mic = next((m for m in mics if m.startswith(default_mic[:28])), default_mic)
    except Exception:
        pass

    system: list[str] = []
    default_system = None
    problem = None
    if IS_WINDOWS:
        system, default_system = _windows_loopbacks()
    elif IS_MAC:
        system, default_system, problem = _mac_targets(sd, saved_system, all_apps)
    return DeviceList(mics, system, default_mic, default_system, problem)


def _is_virtual(name: str) -> bool:
    from .mac_capture import is_virtual_device

    return is_virtual_device(name)


def _mac_targets(sd, saved: str | None = None, all_apps: bool = False) -> tuple[list[str], str | None, str | None]:
    """'Listen to' on macOS: all system audio (default), one app's audio, or a virtual device."""
    from .mac_capture import ALL_SYSTEM_AUDIO, helper_command, is_meeting_app, list_apps

    virtual = [d["name"] for d in sd.query_devices() if d["max_input_channels"] > 0 and _is_virtual(d["name"])]
    virtual = list(dict.fromkeys(virtual))
    if not helper_command():
        from .mac_capture import MISSING_HINT

        return virtual, (virtual[0] if virtual else None), (None if virtual else MISSING_HINT)
    try:
        running = list_apps()
        apps = [a.label for a in running if all_apps or is_meeting_app(a)]
        if not find(apps + virtual, saved):  # another app was chosen earlier: keep it selectable
            other = find([a.label for a in running], saved)
            apps += [other] if other else []
        problem = None
    except Exception as e:  # e.g. permission not granted yet
        apps, problem = [], str(e)
    return apps + virtual, ALL_SYSTEM_AUDIO, problem


def _windows_loopbacks() -> tuple[list[str], str | None]:
    import pyaudiowpatch as pyaudio

    pa = pyaudio.PyAudio()
    try:
        names = [d["name"] for d in pa.get_loopback_device_info_generator()]
        default = None
        try:
            wasapi = pa.get_host_api_info_by_type(pyaudio.paWASAPI)
            speakers = pa.get_device_info_by_index(wasapi["defaultOutputDevice"])["name"]
            default = next((n for n in names if speakers in n), None)
        except Exception:
            pass
        return names, default
    finally:
        pa.terminate()


def find(names: list[str], wanted: str | None) -> str | None:
    """The device a saved setting (a name substring) refers to, or None if it's gone."""
    if not wanted:
        return None
    w = wanted.lower()
    return next((n for n in names if n.lower() == w), None) or next((n for n in names if w in n.lower()), None)


def level_to_meter(rms: float) -> float:
    """RMS (0..1) -> meter position (0..1) on a -60..0 dBFS scale."""
    if rms <= 1e-6:
        return 0.0
    return max(0.0, min(1.0, (20 * math.log10(rms) + 60) / 60))


class LevelMonitor:
    """Opens a source just to measure its level (no recording)."""

    def __init__(self, source: AudioSource):
        self.source = source
        self._level = 0.0
        self._last = 0.0
        self._lock = threading.Lock()
        self.error: str | None = None

    @classmethod
    def for_mic(cls, device: str | None) -> "LevelMonitor":
        from .mic import MicSource

        return cls(MicSource(device))

    @classmethod
    def for_system(cls, device: str | None) -> "LevelMonitor":
        if IS_WINDOWS:
            from .windows_loopback import WindowsLoopbackSource

            return cls(WindowsLoopbackSource(device))
        from .mac_capture import make_mac_system_source

        return cls(make_mac_system_source(device))

    def _on_frames(self, frames: np.ndarray) -> None:
        lvl = float(np.sqrt(np.mean(frames**2))) if frames.size else 0.0
        with self._lock:
            # fast attack, slow release, like a VU meter
            self._level = lvl if lvl > self._level else self._level * 0.85 + lvl * 0.15
            self._last = time.monotonic()

    def start(self) -> None:
        self.source.start(self._on_frames)

    def stop(self) -> None:
        try:
            self.source.stop()
        except Exception:
            pass

    @property
    def level(self) -> float:
        with self._lock:
            return self._level if time.monotonic() - self._last < SILENCE_AFTER else 0.0

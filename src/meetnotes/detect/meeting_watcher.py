"""Notices when a meeting app starts (and stops) using the microphone.

Windows records which app is using the mic in the registry
(CapabilityAccessManager\\ConsentStore\\microphone): an entry whose LastUsedTimeStop
is 0 is using it right now. Packaged apps (new Teams: MSTeams_8wekyb3d8bbwe) are
listed by package name, desktop apps by their exe path. No permissions are needed.

macOS has no per-app equivalent without extra permissions, so it checks whether the
default input device is in use by any process, and which meeting apps are running.
That can't tell MeetNotes' own mic use apart, so callers pause polling while
MeetNotes itself has the mic open.
"""

from __future__ import annotations

import re
import subprocess
import sys
from dataclasses import dataclass
from typing import Callable, Iterable

# Friendly names for prompts, by id/path fragment (first match wins).
FRIENDLY = (
    ("msteams", "Microsoft Teams"), ("teams", "Microsoft Teams"), ("zoom", "Zoom"), ("webex", "Webex"),
    ("slack", "Slack"), ("facetime", "FaceTime"), ("gotomeeting", "GoTo Meeting"), ("bluejeans", "BlueJeans"),
    ("chrome", "Google Chrome"), ("msedge", "Microsoft Edge"), ("firefox", "Firefox"), ("brave", "Brave"),
    ("safari", "Safari"), ("arc", "Arc"), ("opera", "Opera"), ("vivaldi", "Vivaldi"),
)
_MIC_KEY = r"Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\microphone"


@dataclass(frozen=True)
class MicUser:
    key: str    # registry key name / process name: identifies one app
    name: str   # friendly name for the prompt


def _app_stem(key: str) -> str:
    """'C:#Program Files#Google#Chrome#Application#chrome.exe' -> 'chrome';
    'MSTeams_8wekyb3d8bbwe' -> 'msteams'; '/Applications/zoom.us.app/.../zoom.us' -> 'zoom.us'."""
    low = key.lower()
    if "#" in low or "\\" in low or "/" in low:
        low = re.split(r"[#\\/]", low)[-1]
    else:
        low = low.split("_")[0]  # packaged app id
    return re.sub(r"\.exe$", "", low)


def _matches_one(stem: str, pattern: str) -> bool:
    p = pattern.strip().lower()
    if not p:
        return False
    # a word of the name starts with the pattern ('ms-teams' ~ 'teams'), or a longer pattern
    # appears anywhere ('msteams' ~ 'teams'); short ones like 'arc' must not match 'searchhost'
    return any(w.startswith(p) for w in re.split(r"[^a-z0-9]+", stem) if w) or (len(p) >= 5 and p in stem)


def friendly_name(key: str) -> str:
    stem = _app_stem(key)
    for frag, name in FRIENDLY:
        if _matches_one(stem, frag):
            return name
    tail = re.split(r"[#\\/]", key)[-1]
    return re.sub(r"\.exe$", "", tail, flags=re.I) or key


def matches(key: str, patterns: Iterable[str]) -> bool:
    """Does the app's own name (not its folder) match one of the configured fragments?"""
    stem = _app_stem(key)
    return any(_matches_one(stem, p) for p in patterns)


# ---------------------------------------------------------------- platform probes
def windows_mic_users() -> list[str]:
    """Registry keys of apps using the microphone right now."""
    import winreg

    active: list[str] = []

    def scan(path: str) -> None:
        try:
            root = winreg.OpenKey(winreg.HKEY_CURRENT_USER, path)
        except OSError:
            return
        with root:
            i = 0
            while True:
                try:
                    name = winreg.EnumKey(root, i)
                except OSError:
                    break
                i += 1
                if name == "NonPackaged":
                    continue
                try:
                    with winreg.OpenKey(root, name) as k:
                        start = winreg.QueryValueEx(k, "LastUsedTimeStart")[0]
                        stop = winreg.QueryValueEx(k, "LastUsedTimeStop")[0]
                except OSError:
                    continue
                if start and not stop:
                    active.append(name)

    scan(_MIC_KEY)
    scan(_MIC_KEY + r"\NonPackaged")
    return active


def _fourcc(s: str) -> int:
    return int.from_bytes(s.encode("ascii"), "big")


def mac_mic_in_use() -> bool:
    """Is the default input device being used by any process (CoreAudio)?"""
    import ctypes

    ca = ctypes.CDLL("/System/Library/Frameworks/CoreAudio.framework/CoreAudio")

    class Address(ctypes.Structure):
        _fields_ = [("selector", ctypes.c_uint32), ("scope", ctypes.c_uint32), ("element", ctypes.c_uint32)]

    def get_u32(obj: int, selector: str) -> int:
        addr = Address(_fourcc(selector), _fourcc("glob"), 0)
        value, size = ctypes.c_uint32(0), ctypes.c_uint32(4)
        err = ca.AudioObjectGetPropertyData(ctypes.c_uint32(obj), ctypes.byref(addr), 0, None,
                                            ctypes.byref(size), ctypes.byref(value))
        if err:
            raise OSError(f"CoreAudio error {err}")
        return value.value

    device = get_u32(1, "dIn ")  # kAudioObjectSystemObject, kAudioHardwarePropertyDefaultInputDevice
    return bool(device) and bool(get_u32(device, "gone"))  # kAudioDevicePropertyDeviceIsRunningSomewhere


def mac_running_apps() -> list[str]:
    out = subprocess.run(["ps", "-axo", "comm="], capture_output=True, text=True, timeout=5).stdout
    return [line.rsplit("/", 1)[-1] for line in out.splitlines() if "/Applications/" in line or "/System/" in line]


def mac_mic_users(patterns: Iterable[str]) -> list[str]:
    if not mac_mic_in_use():
        return []
    apps = [a for a in mac_running_apps() if matches(a, patterns)]
    # dedicated meeting apps before browsers, which are almost always open
    apps.sort(key=lambda a: next((i for i, (f, _) in enumerate(FRIENDLY) if f in a.lower()), 99))
    return apps[:1] or ["a call"]


def default_probe(patterns: Iterable[str]) -> Callable[[], list[str]]:
    patterns = list(patterns)
    if sys.platform == "win32":
        return lambda: [k for k in windows_mic_users() if matches(k, patterns)]
    if sys.platform == "darwin":
        return lambda: mac_mic_users(patterns)
    return lambda: []


# ---------------------------------------------------------------- watcher
class MeetingWatcher:
    """Turns repeated probes into start/end events, one per app."""

    def __init__(self, probe: Callable[[], list[str]]):
        self.probe = probe
        self.active: dict[str, MicUser] = {}
        self._primed = False

    def poll(self) -> tuple[list[MicUser], list[MicUser]]:
        """(apps that started using the mic, apps that stopped) since the last poll.

        The first poll only records the current state: a call already running when
        MeetNotes starts doesn't trigger a prompt.
        """
        try:
            now = {k: MicUser(k, friendly_name(k)) for k in self.probe()}
        except Exception:
            return [], []
        started = [u for k, u in now.items() if k not in self.active]
        ended = [u for k, u in self.active.items() if k not in now]
        self.active = now
        if not self._primed:
            self._primed = True
            return [], []
        return started, ended

    def reset(self) -> None:
        """Forget state (e.g. after pausing): the next poll only primes again."""
        self.active = {}
        self._primed = False

"""System-audio capture on macOS.

The native helper `mac_audiotap` (native/mac_audiotap, built with
scripts/build_mac_helper.sh) uses ScreenCaptureKit to capture everything the Mac
plays, or just one app such as Microsoft Teams, and streams float32 PCM to us over
stdout. It needs the Screen & System Audio Recording permission once; no virtual
audio driver is needed.

A virtual device such as BlackHole still works as a fallback: pick it in
"Listen to" and it is recorded like a microphone.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .base import AudioSource, FrameCallback

ALL_SYSTEM_AUDIO = "All system audio"
SAMPLE_RATE = 48000
CHANNELS = 2
START_TIMEOUT = 15.0  # the first start can wait on the permission prompt
VIRTUAL_DEVICE_HINTS = ("blackhole", "loopback audio", "soundflower")

# The apps offered in "Listen to" (when running): ones that host calls, then browsers (Teams/Meet on the web).
MEETING_APPS = (
    "com.microsoft.teams2", "com.microsoft.teams", "us.zoom.xos", "com.cisco.webexmeetingsapp",
    "com.webex.meetingmanager", "com.tinyspeck.slackmacgap", "com.apple.FaceTime", "com.hnc.Discord",
    "com.google.Chrome", "com.microsoft.edgemac", "com.apple.Safari", "org.mozilla.firefox",
    "company.thebrowser.Browser", "com.brave.Browser",
)


class HelperMissing(RuntimeError):
    pass


class CapturePermissionError(RuntimeError):
    pass


@dataclass
class MacApp:
    bundle_id: str
    name: str

    @property
    def label(self) -> str:
        """How the app appears in "Listen to" and in config.json."""
        return f"{self.name} ({self.bundle_id})"


def helper_command() -> list[str] | None:
    """How to run mac_audiotap, or None if it hasn't been built."""
    env = os.environ.get("MEETNOTES_AUDIOTAP")
    if env:
        return [env]
    here = Path(__file__).resolve()
    candidates = [
        here.parent.parent / "bin" / "mac_audiotap",                                    # scripts/build_mac_helper.sh
        here.parents[3] / "native" / "mac_audiotap" / ".build" / "release" / "mac_audiotap",  # plain swift build
    ]
    if getattr(sys, "frozen", False):  # packaged app (phase 6)
        candidates.insert(0, Path(sys.executable).parent / "mac_audiotap")
    for c in candidates:
        if c.is_file() and os.access(c, os.X_OK):
            return [str(c)]
    return None


MISSING_HINT = ("The macOS audio helper isn't built yet. Run sh scripts/build_mac_helper.sh once "
                "(needs the Command Line Tools: xcode-select --install), or pick a BlackHole device.")


def _require_helper(command: list[str] | None = None) -> list[str]:
    cmd = command or helper_command()
    if not cmd:
        raise HelperMissing(MISSING_HINT)
    return cmd


def _run_json(cmd: list[str], *args: str, timeout: float = 10) -> dict:
    p = subprocess.run([*cmd, *args], capture_output=True, timeout=timeout)
    if p.returncode != 0:
        raise _error_from_stderr(p.stderr.decode("utf-8", "replace"))
    return json.loads(p.stdout.decode("utf-8"))


def _error_from_stderr(text: str) -> RuntimeError:
    for line in reversed(text.strip().splitlines()):
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if ev.get("event") == "error":
            cls = CapturePermissionError if ev.get("code") == "permission" else RuntimeError
            return cls(ev.get("message", "mac_audiotap failed"))
    return RuntimeError(text.strip() or "mac_audiotap failed")


def screen_recording_allowed(command: list[str] | None = None) -> bool:
    return bool(_run_json(_require_helper(command), "check").get("screen_recording"))


def request_permission(command: list[str] | None = None) -> bool:
    return bool(_run_json(_require_helper(command), "request").get("screen_recording"))


def list_apps(command: list[str] | None = None) -> list[MacApp]:
    """Running apps whose audio can be captured on its own; meeting apps and browsers first."""
    data = _run_json(_require_helper(command), "list")
    apps = [MacApp(a["bundle_id"], a["name"]) for a in data.get("apps", [])]
    rank = {b.lower(): i for i, b in enumerate(MEETING_APPS)}
    return sorted(apps, key=lambda a: (rank.get(a.bundle_id.lower(), len(rank)), a.name.lower()))


def is_meeting_app(app: MacApp) -> bool:
    return app.bundle_id.lower() in {b.lower() for b in MEETING_APPS}


def parse_target(device: str | None) -> str | None:
    """'Microsoft Teams (com.microsoft.teams2)' -> 'com.microsoft.teams2'; None/'All system audio' -> None.

    A bare bundle id or app name is passed through (the helper matches either).
    """
    if not device or device.strip().lower() == ALL_SYSTEM_AUDIO.lower():
        return None
    m = re.search(r"\(([A-Za-z0-9.\-_]+)\)\s*$", device)
    return m.group(1) if m else device.strip()


def is_virtual_device(device: str | None) -> bool:
    return bool(device) and any(h in device.lower() for h in VIRTUAL_DEVICE_HINTS)


class MacSystemAudioSource(AudioSource):
    """Runs `mac_audiotap capture` and feeds its PCM stream to the recorder."""

    def __init__(self, device: str | None = None, command: list[str] | None = None):
        self._cmd = _require_helper(command)
        self.target = parse_target(device)
        self.name = device if self.target else ALL_SYSTEM_AUDIO
        self.samplerate = SAMPLE_RATE
        self.channels = CHANNELS
        self._proc: subprocess.Popen | None = None
        self._threads: list[threading.Thread] = []
        self.error: str | None = None

    def start(self, callback: FrameCallback) -> None:
        args = [*self._cmd, "capture", "--sample-rate", str(self.samplerate),
                "--channels", str(self.channels), "--exclude-pid", str(os.getpid())]
        if self.target:
            args += ["--app", self.target]
        self._proc = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                      stderr=subprocess.PIPE, bufsize=0)
        started = threading.Event()
        failure: list[RuntimeError] = []

        def read_events() -> None:
            assert self._proc and self._proc.stderr
            for raw in self._proc.stderr:
                line = raw.decode("utf-8", "replace").strip()
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue  # stray system log output
                kind = ev.get("event")
                if kind == "started":
                    if ev.get("source"):
                        self.name = ev["source"]
                    started.set()
                elif kind == "error":
                    err = _error_from_stderr(line)
                    failure.append(err)
                    self.error = str(err)
                    started.set()
                elif kind == "warning":
                    self.error = ev.get("message")
            started.set()  # helper exited

        def read_audio() -> None:
            assert self._proc and self._proc.stdout
            frame_bytes = 4 * self.channels
            chunk = (self.samplerate // 50) * frame_bytes  # ~20 ms reads
            pending = b""
            while True:
                data = self._proc.stdout.read(chunk)
                if not data:
                    break
                pending += data
                usable = len(pending) - len(pending) % frame_bytes
                if usable:
                    frames = np.frombuffer(pending[:usable], dtype="<f4").reshape(-1, self.channels)
                    pending = pending[usable:]
                    callback(frames.copy())

        for fn in (read_events, read_audio):
            t = threading.Thread(target=fn, name=f"audiotap-{fn.__name__}", daemon=True)
            t.start()
            self._threads.append(t)

        if not started.wait(START_TIMEOUT):
            self.stop()
            raise RuntimeError("The macOS audio helper did not start in time.")
        if failure or self._proc.poll() is not None:
            self.stop()
            raise failure[0] if failure else RuntimeError("The macOS audio helper exited unexpectedly.")

    def stop(self) -> None:
        proc, self._proc = self._proc, None
        if proc is None:
            return
        try:
            if proc.stdin:
                proc.stdin.close()  # the helper stops when its stdin closes
            proc.wait(timeout=3)
        except Exception:
            proc.kill()
            proc.wait(timeout=3)
        for t in self._threads:
            t.join(timeout=2)
        self._threads.clear()


def make_mac_system_source(device: str | None) -> AudioSource:
    """A BlackHole-style virtual device is recorded like a mic; anything else goes through the helper."""
    if is_virtual_device(device):
        from .mic import MicSource

        src = MicSource(device)
        src.channels = 2
        return src
    return MacSystemAudioSource(device)

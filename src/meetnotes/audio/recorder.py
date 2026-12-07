"""Records the mic and system audio into separate, crash-safe WAV tracks."""

from __future__ import annotations

import json
import queue
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import numpy as np
import soundfile as sf

from ..config import IS_MAC, IS_WINDOWS, Settings
from .base import AudioSource
from .mic import MicSource

HEADER_UPDATE_SECONDS = 2.0
GAP_TOLERANCE_SECONDS = 0.2
_SFC_UPDATE_HEADER_NOW = 0x1060  # libsndfile: rewrite header so the file is valid mid-recording
TRACK_SAMPLE_RATE = 16000  # mono 16 kHz: what Whisper uses, ~115 MB/hour per track


@dataclass
class TrackWriter:
    """Writes one source to a WAV file from a background thread.

    The audio callback only enqueues frames; this thread downmixes to mono,
    resamples to 16 kHz, writes to disk, computes a level for meters, and pads
    gaps with silence (WASAPI loopback sends nothing while the system is
    silent) so tracks stay time-aligned.
    """

    source: AudioSource
    path: Path
    t0: float
    level: float = 0.0
    frames_written: int = 0
    _q: queue.Queue = field(default_factory=lambda: queue.Queue(maxsize=2000))
    _thread: threading.Thread | None = None
    _stop: threading.Event = field(default_factory=threading.Event)
    paused: bool = False
    error: str | None = None

    def on_frames(self, frames: np.ndarray) -> None:
        try:
            self._q.put_nowait((time.monotonic(), frames))
        except queue.Full:
            pass  # disk stalled; dropping is better than blocking the audio thread

    def start(self) -> None:
        import soxr

        self._file = sf.SoundFile(
            str(self.path), mode="w", samplerate=TRACK_SAMPLE_RATE,
            channels=1, subtype="PCM_16", format="WAV",
        )
        self._resampler = (
            soxr.ResampleStream(self.source.samplerate, TRACK_SAMPLE_RATE, 1, dtype="float32", quality="HQ")
            if self.source.samplerate != TRACK_SAMPLE_RATE else None
        )
        self._thread = threading.Thread(target=self._run, name=f"writer-{self.path.stem}", daemon=True)
        self._thread.start()
        self.source.start(self.on_frames)

    def _update_header(self) -> None:
        try:
            from soundfile import _ffi, _snd  # type: ignore[attr-defined]

            _snd.sf_command(self._file._file, _SFC_UPDATE_HEADER_NOW, _ffi.NULL, 0)
        except Exception:
            pass

    def _run(self) -> None:
        sr = TRACK_SAMPLE_RATE
        last_header = time.monotonic()
        try:
            while not (self._stop.is_set() and self._q.empty()):
                try:
                    arrived, frames = self._q.get(timeout=0.25)
                except queue.Empty:
                    continue
                if self.paused:
                    continue
                self.level = float(np.sqrt(np.mean(frames**2))) if frames.size else 0.0
                mono = frames.mean(axis=1, dtype=np.float32) if frames.ndim == 2 else frames
                if self._resampler is not None:
                    mono = self._resampler.resample_chunk(mono)
                expected_end = int((arrived - self.t0) * sr)
                gap = expected_end - self.frames_written - len(mono)
                if gap > GAP_TOLERANCE_SECONDS * sr:
                    self._file.write(np.zeros(gap, dtype=np.float32))
                    self.frames_written += gap
                self._file.write(mono)
                self.frames_written += len(mono)
                if arrived - last_header > HEADER_UPDATE_SECONDS:
                    self._update_header()
                    last_header = arrived
        except Exception as e:  # surface to UI instead of dying silently
            self.error = repr(e)

    def stop(self) -> None:
        try:
            self.source.stop()
        finally:
            self._stop.set()
            if self._thread:
                self._thread.join(timeout=10)
            if self._resampler is not None:
                tail = self._resampler.resample_chunk(np.zeros(0, dtype=np.float32), last=True)
                self._file.write(tail)
                self.frames_written += len(tail)
            # pad the end so both tracks have the same duration
            end = int((time.monotonic() - self.t0) * TRACK_SAMPLE_RATE)
            if end > self.frames_written and not self.paused:
                self._file.write(np.zeros(end - self.frames_written, dtype=np.float32))
                self.frames_written = end
            self._file.close()

    @property
    def seconds(self) -> float:
        return self.frames_written / TRACK_SAMPLE_RATE


def make_system_source(settings: Settings) -> AudioSource:
    if IS_WINDOWS:
        from .windows_loopback import WindowsLoopbackSource

        return WindowsLoopbackSource(settings.loopback_device)
    if IS_MAC:
        from .mac_capture import make_mac_system_source

        return make_mac_system_source(settings.loopback_device)
    raise RuntimeError("System audio capture is only implemented for Windows and macOS")


def new_meeting_dir(settings: Settings, title: str | None) -> Path:
    stamp = datetime.now().strftime("%Y-%m-%d_%H%M%S")
    slug = "".join(c if c.isalnum() else "-" for c in (title or "meeting").lower()).strip("-")[:40]
    d = settings.meetings_dir / f"{stamp}_{slug or 'meeting'}"
    d.mkdir(parents=True, exist_ok=False)
    return d


class Recorder:
    """Starts/stops mic + system capture into a new meeting folder."""

    def __init__(self, settings: Settings, title: str | None = None, capture_system: bool = True):
        self.settings = settings
        self.title = title or "Untitled meeting"
        self.capture_system = capture_system
        self.dir: Path | None = None
        self.tracks: dict[str, TrackWriter] = {}
        self.started_at: datetime | None = None

    def start(self) -> Path:
        self.dir = new_meeting_dir(self.settings, self.title)
        self.started_at = datetime.now()
        t0 = time.monotonic()
        sources: dict[str, AudioSource] = {"mic": MicSource(self.settings.mic_device)}
        if self.capture_system:
            sources["system"] = make_system_source(self.settings)
        for name, src in sources.items():
            self.tracks[name] = TrackWriter(src, self.dir / f"{name}.wav", t0)
        for tw in self.tracks.values():
            tw.start()
        self._write_meta(status="recording")
        return self.dir

    def stop(self) -> Path:
        for tw in self.tracks.values():
            tw.stop()
        self._write_meta(status="recorded")
        assert self.dir is not None
        return self.dir

    @property
    def elapsed(self) -> float:
        return max((t.seconds for t in self.tracks.values()), default=0.0)

    def levels(self) -> dict[str, float]:
        return {k: t.level for k, t in self.tracks.items()}

    def errors(self) -> dict[str, str]:
        out = {}
        for k, t in self.tracks.items():
            err = t.error or getattr(t.source, "error", None)  # writer failure, or the capture helper's
            if err:
                out[k] = err
        return out

    def _write_meta(self, status: str) -> None:
        assert self.dir is not None and self.started_at is not None
        meta = {
            "title": self.title,
            "started_at": self.started_at.isoformat(timespec="seconds"),
            "status": status,
            "duration_sec": round(self.elapsed, 1),
            "tracks": {k: {"file": t.path.name, "device": t.source.describe()} for k, t in self.tracks.items()},
        }
        path = self.dir / "meta.json"
        if path.exists():  # keep anything else written meanwhile (e.g. notes typed during the meeting)
            meta = json.loads(path.read_text(encoding="utf-8")) | meta
        path.write_text(json.dumps(meta, indent=2), encoding="utf-8")


def recover_interrupted(meetings_dir: Path, idle_seconds: float = 15.0) -> list[Path]:
    """Mark recordings left in 'recording' state by a crash as 'recorded'.

    The WAV headers are refreshed every few seconds while recording, so the audio is
    usable. A folder whose tracks were written to recently is assumed to still be
    recording (e.g. by the CLI in another window) and is left alone.
    """
    fixed = []
    if not meetings_dir.is_dir():
        return fixed
    now = time.time()
    for d in meetings_dir.iterdir():
        meta_path = d / "meta.json"
        if not meta_path.exists():
            continue
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if meta.get("status") != "recording":
            continue
        tracks = list(d.glob("*.wav"))
        if any(now - t.stat().st_mtime < idle_seconds for t in tracks):
            continue
        duration = 0.0
        for t in tracks:
            try:
                duration = max(duration, sf.info(str(t)).duration)
            except Exception:
                pass
        meta.update(status="recorded", duration_sec=round(duration, 1), interrupted=True)
        meta_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")
        fixed.append(d)
    return fixed

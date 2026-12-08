"""Audio player bar: plays a meeting's tracks together (mic + system, or the imported file)."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QTimer, QUrl, Qt, Signal
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtWidgets import QHBoxLayout, QLabel, QSlider, QToolButton, QWidget

from . import theme
from .icons import icon

from ..pipeline.process import AUDIO_EXTS
from .common import fmt_clock

DRIFT_TOLERANCE_MS = 120


def meeting_tracks(folder: Path) -> list[Path]:
    tracks = [folder / f"{n}.wav" for n in ("system", "mic") if (folder / f"{n}.wav").exists()]
    if tracks:
        return tracks
    return [p for p in sorted(folder.iterdir()) if p.suffix.lower() in AUDIO_EXTS][:1] if folder.is_dir() else []


class AudioPlayer(QWidget):
    position_changed = Signal(float)  # seconds
    duration_changed = Signal(float)  # seconds

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._players: list[tuple[QMediaPlayer, QAudioOutput]] = []
        self._pending: float | None = None
        self._play_when_loaded = False
        self._dragging = False

        self.play_btn = QToolButton()
        self.play_btn.setToolTip("Play / pause (Space)")
        self.play_btn.clicked.connect(self.toggle)
        self.back_btn = QToolButton()
        self.back_btn.setToolTip("Back 10 seconds")
        self.back_btn.clicked.connect(lambda: self.seek(self.position() - 10))
        self.fwd_btn = QToolButton()
        self.fwd_btn.setToolTip("Forward 10 seconds")
        self.fwd_btn.clicked.connect(lambda: self.seek(self.position() + 10))
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.sliderPressed.connect(lambda: setattr(self, "_dragging", True))
        self.slider.sliderReleased.connect(self._slider_released)
        self.time_label = QLabel("0:00 / 0:00")
        self.speed_btn = QToolButton(text="1×")
        self.speed_btn.setToolTip("Playback speed")
        self.speed_btn.clicked.connect(self._cycle_speed)
        self._speed = 1.0

        theme.set_variant(self.play_btn, "filled-icon")
        for b in (self.back_btn, self.fwd_btn):
            theme.set_variant(b, "icon")
        theme.set_role(self.time_label, "muted")
        self._playing = False
        self._icons()
        theme.notifier.changed.connect(lambda _t: self._icons())
        lay = QHBoxLayout(self)
        lay.setContentsMargins(4, 8, 4, 4)
        lay.setSpacing(6)
        for w in (self.back_btn, self.play_btn, self.fwd_btn):
            lay.addWidget(w)
        lay.addWidget(self.slider, 1)
        lay.addWidget(self.time_label)
        lay.addWidget(self.speed_btn)

        self._sync = QTimer(self, interval=2000)
        self._sync.timeout.connect(self._resync)
        self.set_enabled(False)

    # ------------------------------------------------------------------ loading
    def load(self, folder: Path | None) -> None:
        self.unload()
        tracks = meeting_tracks(folder) if folder else []
        for path in tracks:
            out = QAudioOutput(self)
            pl = QMediaPlayer(self)
            pl.setAudioOutput(out)
            pl.setSource(QUrl.fromLocalFile(str(path)))
            pl.setPlaybackRate(self._speed)
            pl.mediaStatusChanged.connect(self._media_status)
            self._players.append((pl, out))
        if self._players:
            main = self._players[0][0]
            main.durationChanged.connect(self._duration)
            main.positionChanged.connect(self._position)
            main.playbackStateChanged.connect(self._state)
        self.set_enabled(bool(self._players))
        self._position(0)

    def unload(self) -> None:
        self._sync.stop()
        for pl, out in self._players:
            pl.stop()
            pl.setSource(QUrl())
            pl.deleteLater()
            out.deleteLater()
        self._players.clear()
        self._pending = None
        self._playing = False
        self._icons()
        self.slider.setRange(0, 0)

    def _icons(self) -> None:
        t = theme.current()
        self.play_btn.setIcon(icon("pause" if self._playing else "play_arrow", t.onPrimary, filled=True))
        self.back_btn.setIcon(icon("replay_10", "onSurfaceVariant"))
        self.fwd_btn.setIcon(icon("forward_10", "onSurfaceVariant"))

    def set_enabled(self, on: bool) -> None:
        for w in (self.play_btn, self.back_btn, self.fwd_btn, self.slider, self.speed_btn):
            w.setEnabled(on)
        self.setToolTip("" if on else "No audio for this meeting")

    # ------------------------------------------------------------------ control
    @property
    def has_audio(self) -> bool:
        return bool(self._players)

    def is_playing(self) -> bool:
        return bool(self._players) and self._players[0][0].playbackState() == QMediaPlayer.PlaybackState.PlayingState

    def position(self) -> float:
        return self._players[0][0].position() / 1000 if self._players else 0.0

    def toggle(self) -> None:
        if self.is_playing():
            self.pause()
        else:
            self.play()

    def play(self) -> None:
        if not self._players:
            return
        if not self._loaded():
            self._play_when_loaded = True
            return
        pos = self._players[0][0].position()
        for pl, _ in self._players:
            if abs(pl.position() - pos) > DRIFT_TOLERANCE_MS:
                pl.setPosition(pos)
            pl.play()
        self._sync.start()

    def pause(self) -> None:
        for pl, _ in self._players:
            pl.pause()
        self._sync.stop()

    def seek(self, seconds: float, play: bool = False) -> None:
        if not self._players:
            return
        seconds = max(0.0, seconds)
        if not self._loaded():
            self._pending = seconds
            self._play_when_loaded = self._play_when_loaded or play
            return
        for pl, _ in self._players:
            pl.setPosition(int(seconds * 1000))
        if play:
            self.play()

    def _loaded(self) -> bool:
        ok = (QMediaPlayer.MediaStatus.LoadedMedia, QMediaPlayer.MediaStatus.BufferedMedia,
              QMediaPlayer.MediaStatus.EndOfMedia, QMediaPlayer.MediaStatus.BufferingMedia)
        return all(pl.mediaStatus() in ok for pl, _ in self._players)

    def _media_status(self, _status) -> None:
        if not self._loaded():
            return
        if self._pending is not None:
            pos, self._pending = self._pending, None
            self.seek(pos)
        if self._play_when_loaded:
            self._play_when_loaded = False
            self.play()

    def _resync(self) -> None:
        """Keep the secondary track(s) aligned with the main one."""
        if not self.is_playing():
            return
        pos = self._players[0][0].position()
        for pl, _ in self._players[1:]:
            if abs(pl.position() - pos) > DRIFT_TOLERANCE_MS:
                pl.setPosition(pos)

    def _cycle_speed(self) -> None:
        speeds = [1.0, 1.25, 1.5, 2.0]
        self._speed = speeds[(speeds.index(self._speed) + 1) % len(speeds)] if self._speed in speeds else 1.0
        self.speed_btn.setText(f"{self._speed:g}×")
        for pl, _ in self._players:
            pl.setPlaybackRate(self._speed)

    # ------------------------------------------------------------------ signals
    def duration(self) -> float:
        return self._players[0][0].duration() / 1000 if self._players else 0.0

    def _duration(self, ms: int) -> None:
        self.duration_changed.emit(ms / 1000)
        self.slider.setRange(0, ms)
        self._position(self._players[0][0].position() if self._players else 0)

    def _position(self, ms: int) -> None:
        dur = self._players[0][0].duration() if self._players else 0
        if not self._dragging:
            self.slider.setValue(ms)
        self.time_label.setText(f"{fmt_clock(ms / 1000)} / {fmt_clock(dur / 1000)}")
        self.position_changed.emit(ms / 1000)

    def _state(self, state) -> None:
        playing = state == QMediaPlayer.PlaybackState.PlayingState
        self._playing = playing
        self._icons()
        if not playing:
            for pl, _ in self._players[1:]:
                if pl.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
                    pl.pause()

    def _slider_released(self) -> None:
        self._dragging = False
        self.seek(self.slider.value() / 1000)

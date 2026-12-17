"""Record a meeting: pick devices, watch levels, start/stop, take timestamped notes."""

from __future__ import annotations

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QCheckBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ..audio.recorder import Recorder
from ..config import IS_MAC
from ..pipeline.process import write_meta
from ..services import Services
from . import theme
from .common import card, fmt_clock, headline, key_text
from .devices_widget import DeviceSelector
from .icons import icon
SILENT_WARNING_AFTER = 30.0  # seconds without any mic signal before warning


class RecordPage(QWidget):
    recording_changed = Signal(bool)
    recording_started = Signal(str)        # meeting id
    recording_finished = Signal(str)       # meeting id

    def __init__(self, svc: Services, parent: QWidget | None = None):
        super().__init__(parent)
        self.svc = svc
        self.rec: Recorder | None = None
        self._mic_heard = False

        # ---- meeting
        self.title_edit = QLineEdit(placeholderText="Optional. The summary suggests one if you leave it empty.")
        self.speakers_spin = QSpinBox()
        self.speakers_spin.setRange(0, 20)
        self.speakers_spin.setSpecialValueText("Detect automatically")
        self.speakers_spin.setToolTip("How many other people will speak. Giving the exact number helps "
                                      "speaker identification.")
        self.mic_only = QCheckBox("Record only my microphone (in-person meeting)")
        self.process_check = QCheckBox("Transcribe and summarize when I stop")
        self.process_check.setChecked(svc.settings.process_after_recording)
        self.process_check.toggled.connect(self._process_toggled)

        meeting_box, ml = card("Meeting")
        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        form.setVerticalSpacing(10)
        ml.addLayout(form)
        ml.addStretch(1)
        form.addRow("Title:", self.title_edit)
        form.addRow("Other speakers:", self.speakers_spin)
        form.addRow("", self.mic_only)
        form.addRow("", self.process_check)

        # ---- devices
        self.devices = DeviceSelector(svc.settings)
        dev_box, dl = card("Audio")
        dl.addWidget(self.devices)
        hint = theme.set_role(QLabel("Play something or talk: the bar of the channel you'll record should "
                                     "move. “Listen to” must be the output your meeting app plays through."),
                              "muted")
        hint.setWordWrap(True)
        dl.addWidget(hint)
        dl.addStretch(1)
        self.mic_only.toggled.connect(lambda on: (self.devices.system_combo.setEnabled(not on),
                                                  self.devices.system_meter.setEnabled(not on)))

        # ---- record button + timer
        self.record_btn = QPushButton()
        self.record_btn.setIconSize(QSize(24, 24))
        self._style_record_button(False)
        theme.notifier.changed.connect(lambda _t: self._style_record_button(self.is_recording))
        self.record_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.record_btn.clicked.connect(self.toggle)
        self.timer_label = QLabel("")
        f = self.timer_label.font()
        f.setPixelSize(36)
        f.setStyleHint(f.StyleHint.Monospace)
        self.timer_label.setFont(f)
        self.status_label = theme.set_role(QLabel(""), "muted")
        self.status_label.setWordWrap(True)
        self.status_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.hero_title = theme.set_role(QLabel(), "title-large")

        # hero: the one thing this page is for
        self.hero = QFrame()
        self.hero.setProperty("card", "hero")
        hl = QHBoxLayout(self.hero)
        hl.setContentsMargins(28, 24, 32, 24)
        hl.setSpacing(24)
        hl.addWidget(self.record_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        words = QVBoxLayout()
        words.setSpacing(4)
        words.addStretch(1)
        words.addWidget(self.hero_title)
        words.addWidget(self.status_label)
        words.addStretch(1)
        hl.addLayout(words, 1)
        hl.addWidget(self.timer_label, 0, Qt.AlignmentFlag.AlignVCenter)
        self._style_hero(False)

        # ---- notes during the meeting
        notes_box, nl = card("Notes")
        self.notes = QPlainTextEdit()
        self.notes.setPlaceholderText(f"Type notes while you record. {key_text('Ctrl+T')} inserts the current time, so "
                                      "you can jump to that moment later.")
        self.stamp_btn = QToolButton(text=f"Insert time ({key_text('Ctrl+T')})")
        self.stamp_btn.setIcon(icon("schedule", "primary"))
        self.stamp_btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.stamp_btn.setToolTip("While recording: the time into the recording (you can jump to it later).\n"
                                  "Otherwise: the time of day.")
        self.stamp_btn.clicked.connect(self._insert_timestamp)
        QShortcut(QKeySequence("Ctrl+T"), self.notes, self._insert_timestamp,
                  context=Qt.ShortcutContext.WidgetShortcut)
        nl.addWidget(self.notes)
        nl.addWidget(self.stamp_btn, 0, Qt.AlignmentFlag.AlignRight)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)
        lay.addWidget(headline("New recording"))
        lay.addWidget(self.hero)
        top = QHBoxLayout()
        top.setSpacing(12)
        top.addWidget(meeting_box, 1)
        top.addWidget(dev_box, 1)
        lay.addLayout(top)
        lay.addWidget(notes_box, 1)

        self._tick_timer = QTimer(self, interval=100)
        self._tick_timer.timeout.connect(self._tick)
        self._notes_timer = QTimer(self, interval=10_000)  # keep notes on disk in case of a crash
        self._notes_timer.timeout.connect(self._save_notes)

    def _style_record_button(self, recording: bool) -> None:
        """M3 extended FAB: red 'Start recording', or a tonal 'Stop recording' while recording."""
        if hasattr(self, "hero"):
            self._style_hero(recording)
        if recording:
            theme.set_variant(self.record_btn, "fab")
            self.record_btn.setIcon(icon("stop", "onPrimaryContainer", filled=True))
            self.record_btn.setText("Stop recording")
        else:
            theme.set_variant(self.record_btn, "fab-danger")
            self.record_btn.setIcon(icon("fiber_manual_record", "onError", filled=True))
            self.record_btn.setText("Start recording")

    def _style_hero(self, recording: bool) -> None:
        self.hero.setProperty("card", "rec" if recording else "hero")
        for w in (self.hero, *self.hero.findChildren(QLabel)):
            w.style().unpolish(w)
            w.style().polish(w)
        if not recording:
            self.timer_label.setText("")
        elif not self.timer_label.text():
            self.timer_label.setText("0:00:00")
        self.hero_title.setText("Recording" if recording else "Ready when you are")
        if not recording and not self.status_label.text():
            self.status_label.setText("Audio stays on this computer. Check that the level bars below move, "
                                      "then start.")

    # ------------------------------------------------------------------ visibility: meters only when shown
    def showEvent(self, e) -> None:
        super().showEvent(e)
        if not self.is_recording:
            self.devices.start_monitoring()

    def hideEvent(self, e) -> None:
        super().hideEvent(e)
        self.devices.stop_monitoring()

    # ------------------------------------------------------------------ recording
    @property
    def is_recording(self) -> bool:
        return self.rec is not None

    @property
    def meeting_id(self) -> str | None:
        return self.rec.dir.name if self.rec and self.rec.dir else None

    def toggle(self) -> None:
        if self.is_recording:
            self.stop()
        else:
            self.start()

    def start(self) -> bool:
        if self.is_recording:
            return True
        self.devices.stop_monitoring()  # free the devices
        settings = self.svc.settings.model_copy()
        settings.loopback_device, settings.mic_device = self.devices.selected()
        rec = Recorder(settings, self.title_edit.text().strip() or None, capture_system=not self.mic_only.isChecked())
        try:
            folder = rec.start()
        except Exception as e:
            for tw in rec.tracks.values():
                try:
                    tw.stop()
                except Exception:
                    pass
            if rec.dir and rec.dir.exists() and not any(p.stat().st_size > 100 for p in rec.dir.glob("*.wav")):
                import shutil

                shutil.rmtree(rec.dir, ignore_errors=True)
            QMessageBox.critical(self, "Can't start recording", f"{e}\n\nCheck the devices under Audio.")
            if self.isVisible():
                self.devices.start_monitoring()
            return False
        self.rec = rec
        self._mic_heard = False
        if self.notes.toPlainText().strip():
            self._save_notes()
        self.svc.repo.ingest(folder)
        self.devices.set_locked(True)
        self.mic_only.setEnabled(False)
        self._style_record_button(True)
        self.status_label.setText(f"Recording to {folder}")
        theme.set_role(self.status_label, "muted")
        self._tick_timer.start()
        self._notes_timer.start()
        self.recording_changed.emit(True)
        self.recording_started.emit(folder.name)
        return True

    def stop(self) -> str | None:
        if not self.rec:
            return None
        rec = self.rec
        self._tick_timer.stop()
        self._notes_timer.stop()
        try:
            folder = rec.stop()
        finally:
            self.rec = None
        mid = folder.name
        self._save_notes(folder)
        self.svc.repo.ingest(folder)
        notes = self.notes.toPlainText()
        if notes.strip():
            self.svc.repo.set_notes(mid, notes)
        if self.process_check.isChecked():
            opts = {"speakers": self.speakers_spin.value()} if self.speakers_spin.value() else {}
            self.svc.queue.submit(mid, "process", **opts)

        # reset for the next meeting
        self.title_edit.clear()
        self.notes.clear()
        self.speakers_spin.setValue(0)
        self.devices.set_locked(False)
        self.mic_only.setEnabled(True)
        self._style_record_button(False)
        self.timer_label.setText("")
        self.status_label.setText(f"Saved {fmt_clock(rec.elapsed)} of audio.")
        self.devices.show_levels({})
        if self.isVisible():
            self.devices.start_monitoring()
        self.recording_changed.emit(False)
        self.recording_finished.emit(mid)
        return mid

    def _tick(self) -> None:
        rec = self.rec
        if not rec:
            return
        self.timer_label.setText(fmt_clock(rec.elapsed))
        levels = rec.levels()
        self.devices.show_levels(levels)
        problems = [f"{k}: {e}" for k, e in rec.errors().items()]
        # Noise gates (e.g. Sonar) output exact silence between words, so only warn if the mic
        # has produced no sound at all since the start. The system track is silent whenever nobody talks.
        if levels.get("mic", 0.0) > 1e-4:
            self._mic_heard = True
        if "mic" in rec.tracks and not self._mic_heard and rec.elapsed > SILENT_WARNING_AFTER:
            problems.append("No sound from your microphone yet. If you have spoken, check that the right "
                            "microphone is selected and " + (
                                "that MeetNotes (or your Terminal) is allowed in System Settings → Privacy & "
                                "Security → Microphone." if IS_MAC else "not muted in Windows/Sonar."))
        if problems:
            self.status_label.setText("⚠ " + "  ".join(problems))
            if self.status_label.property("role") != "warning":
                theme.set_role(self.status_label, "warning")
        elif self.status_label.property("role") != "muted":
            self.status_label.setText(f"Recording to {rec.dir}")
            theme.set_role(self.status_label, "muted")

    # ------------------------------------------------------------------ notes
    def _insert_timestamp(self) -> None:
        # While recording: the position in the recording, so the note links to that moment.
        # Otherwise there is no recording to point into, so use the time of day.
        if self.rec is not None:
            stamp = fmt_clock(self.rec.elapsed)
        else:
            from datetime import datetime

            stamp = datetime.now().strftime("%I:%M %p").lstrip("0")
        cur = self.notes.textCursor()
        prefix = "" if cur.atBlockStart() else "\n"
        cur.insertText(f"{prefix}[{stamp}] ")
        self.notes.setFocus()

    def _save_notes(self, folder=None) -> None:
        folder = folder or (self.rec.dir if self.rec else None)
        if folder and folder.exists():
            write_meta(folder, notes=self.notes.toPlainText())

    def _process_toggled(self, on: bool) -> None:
        self.svc.settings.process_after_recording = on
        self.svc.settings.save()

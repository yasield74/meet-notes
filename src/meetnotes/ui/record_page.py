"""Record a meeting: pick devices, watch levels, start/stop, take timestamped notes."""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QCheckBox,
    QFormLayout,
    QGroupBox,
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
from .common import fmt_clock, muted_color
from .devices_widget import DeviceSelector

IDLE_STYLE = ("QPushButton { background: #e03131; color: white; border-radius: 22px; font-size: 13pt;"
              " font-weight: 600; padding: 10px 28px; } QPushButton:hover { background: #c92a2a; }")
REC_STYLE = ("QPushButton { background: #343a40; color: white; border-radius: 22px; font-size: 13pt;"
             " font-weight: 600; padding: 10px 28px; } QPushButton:hover { background: #212529; }")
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

        meeting_box = QGroupBox("Meeting")
        form = QFormLayout(meeting_box)
        form.addRow("Title:", self.title_edit)
        form.addRow("Other speakers:", self.speakers_spin)
        form.addRow("", self.mic_only)
        form.addRow("", self.process_check)

        # ---- devices
        self.devices = DeviceSelector(svc.settings)
        dev_box = QGroupBox("Audio")
        dl = QVBoxLayout(dev_box)
        dl.addWidget(self.devices)
        hint = QLabel("Play something or talk: the bar of the channel you'll record should move. "
                      "“Listen to” must be the output your meeting app plays through.")
        hint.setWordWrap(True)
        hint.setStyleSheet(f"color: {muted_color()};")
        dl.addWidget(hint)
        self.mic_only.toggled.connect(lambda on: (self.devices.system_combo.setEnabled(not on),
                                                  self.devices.system_meter.setEnabled(not on)))

        # ---- record button + timer
        self.record_btn = QPushButton("●  Start recording")
        self.record_btn.setStyleSheet(IDLE_STYLE)
        self.record_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.record_btn.clicked.connect(self.toggle)
        self.timer_label = QLabel("")
        f = self.timer_label.font()
        f.setPointSizeF(f.pointSizeF() * 2)
        f.setFamily("Consolas")
        self.timer_label.setFont(f)
        self.status_label = QLabel("")
        self.status_label.setWordWrap(True)
        rec_row = QHBoxLayout()
        rec_row.addWidget(self.record_btn)
        rec_row.addSpacing(16)
        rec_row.addWidget(self.timer_label)
        rec_row.addStretch(1)

        # ---- notes during the meeting
        notes_box = QGroupBox("Notes")
        self.notes = QPlainTextEdit()
        self.notes.setPlaceholderText("Type notes while you record. Ctrl+T inserts the current time, so you "
                                      "can jump to that moment later.")
        self.stamp_btn = QToolButton(text="Insert time (Ctrl+T)")
        self.stamp_btn.clicked.connect(self._insert_timestamp)
        QShortcut(QKeySequence("Ctrl+T"), self.notes, self._insert_timestamp,
                  context=Qt.ShortcutContext.WidgetShortcut)
        nl = QVBoxLayout(notes_box)
        nl.addWidget(self.notes)
        nl.addWidget(self.stamp_btn, 0, Qt.AlignmentFlag.AlignRight)

        lay = QVBoxLayout(self)
        top = QHBoxLayout()
        top.addWidget(meeting_box, 1)
        top.addWidget(dev_box, 1)
        lay.addLayout(top)
        lay.addSpacing(8)
        lay.addLayout(rec_row)
        lay.addWidget(self.status_label)
        lay.addWidget(notes_box, 1)

        self._tick_timer = QTimer(self, interval=100)
        self._tick_timer.timeout.connect(self._tick)
        self._notes_timer = QTimer(self, interval=10_000)  # keep notes on disk in case of a crash
        self._notes_timer.timeout.connect(self._save_notes)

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
        self.record_btn.setText("■  Stop recording")
        self.record_btn.setStyleSheet(REC_STYLE)
        self.status_label.setText(f"Recording to {folder}")
        self.status_label.setStyleSheet(f"color: {muted_color()};")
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
        self.record_btn.setText("●  Start recording")
        self.record_btn.setStyleSheet(IDLE_STYLE)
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
            self.status_label.setStyleSheet("color: #d9480f;")
        elif self.status_label.styleSheet() != f"color: {muted_color()};":
            self.status_label.setText(f"Recording to {rec.dir}")
            self.status_label.setStyleSheet(f"color: {muted_color()};")

    # ------------------------------------------------------------------ notes
    def _insert_timestamp(self) -> None:
        t = self.rec.elapsed if self.rec else 0.0
        cur = self.notes.textCursor()
        prefix = "" if cur.atBlockStart() else "\n"
        cur.insertText(f"{prefix}[{fmt_clock(t)}] ")
        self.notes.setFocus()

    def _save_notes(self, folder=None) -> None:
        folder = folder or (self.rec.dir if self.rec else None)
        if folder and folder.exists():
            write_meta(folder, notes=self.notes.toPlainText())

    def _process_toggled(self, on: bool) -> None:
        self.svc.settings.process_after_recording = on
        self.svc.settings.save()

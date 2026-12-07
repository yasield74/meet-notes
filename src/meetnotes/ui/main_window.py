"""Main window: sidebar navigation, pages, tray icon, global hotkey, drag-and-drop import,
meeting detection and audio retention."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QStackedWidget,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from ..detect.meeting_watcher import MeetingWatcher, MicUser, default_probe
from ..pipeline.process import AUDIO_EXTS, import_file
from ..pipeline.queue import Job
from ..services import Services
from .ask_page import AskPage
from .common import app_icon
from .hotkey import GlobalHotkey
from .meeting_prompt import RecordPrompt, StopPrompt
from .meetings_page import MeetingsPage
from .queue_page import QueuePage
from .record_page import RecordPage
from .search_page import SearchPage
from .settings_dialog import SettingsDialog
from .tasks_page import TasksPage

RECORD, MEETINGS, TASKS, SEARCH, ASK, QUEUE = range(6)
WATCH_INTERVAL_MS = 3000


class _JobBridge(QObject):
    """Re-emits queue events (worker thread) as a Qt signal (delivered on the GUI thread)."""

    job = Signal(object)


class MainWindow(QMainWindow):
    def __init__(self, svc: Services):
        super().__init__()
        self.svc = svc
        self._quitting = False
        self._told_about_tray = False
        self._notify_mid: str | None = None
        self.setWindowTitle("MeetNotes")
        self.setWindowIcon(app_icon())
        self.resize(1360, 860)
        self.setAcceptDrops(True)

        # ---- pages
        self.record_page = RecordPage(svc)
        self.meetings_page = MeetingsPage(svc)
        self.tasks_page = TasksPage(svc)
        self.search_page = SearchPage(svc)
        self.ask_page = AskPage(svc)
        self.queue_page = QueuePage(svc)
        self.stack = QStackedWidget()
        for p in (self.record_page, self.meetings_page, self.tasks_page, self.search_page, self.ask_page,
                  self.queue_page):
            self.stack.addWidget(p)

        # ---- sidebar
        self.nav = QListWidget()
        self.nav.setFixedWidth(170)
        self.nav.setFrameShape(QListWidget.Shape.NoFrame)
        self.nav.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.nav.setStyleSheet("QListWidget { background: transparent; font-size: 11pt; }"
                               "QListWidget::item { padding: 9px 10px; border-radius: 6px; }"
                               "QListWidget::item:selected { background: palette(highlight);"
                               " color: palette(highlighted-text); }")
        for text in ("●  Record", "Meetings", "Tasks", "Search", "Ask", "Queue"):
            self.nav.addItem(QListWidgetItem(text))
        self.nav.currentRowChanged.connect(self.stack.setCurrentIndex)
        settings_btn = QPushButton("Settings")
        settings_btn.setFlat(True)
        settings_btn.clicked.connect(self.open_settings)

        side = QWidget()
        sl = QVBoxLayout(side)
        sl.setContentsMargins(8, 12, 4, 8)
        logo = QLabel("<b style='font-size:15pt'>MeetNotes</b>")
        sl.addWidget(logo)
        sl.addSpacing(8)
        sl.addWidget(self.nav, 1)
        sl.addWidget(settings_btn)

        central = QWidget()
        cl = QHBoxLayout(central)
        cl.setContentsMargins(0, 0, 8, 0)
        cl.addWidget(side)
        cl.addWidget(self.stack, 1)
        self.setCentralWidget(central)

        # ---- status bar: current job
        self.job_label = QLabel()
        self.job_progress = QProgressBar()
        self.job_progress.setMaximumWidth(160)
        self.job_progress.setMaximumHeight(12)
        self.job_progress.setTextVisible(False)
        self.job_progress.hide()
        self.statusBar().addPermanentWidget(self.job_label)
        self.statusBar().addPermanentWidget(self.job_progress)

        # ---- wiring
        self.record_page.recording_changed.connect(self._recording_changed)
        self.record_page.recording_started.connect(lambda _mid: self.meetings_page.reload())
        self.record_page.recording_finished.connect(self._recording_finished)
        self.meetings_page.import_requested.connect(self.import_files)
        for page in (self.tasks_page, self.search_page, self.ask_page, self.queue_page):
            page.open_meeting.connect(self.open_meeting)
        self.meetings_page.view.ask_requested.connect(self.ask_about)
        self.record_page.recording_started.connect(self._consent_reminder)
        self.tasks_page.changed.connect(self.meetings_page.reload)

        self._bridge = _JobBridge(self)
        self._bridge.job.connect(self._on_job)
        svc.queue.add_listener(self._bridge.job.emit)

        self._build_tray()
        self.hotkey = GlobalHotkey(self)
        self.hotkey.activated.connect(self.toggle_recording)
        self._apply_hotkey()

        shortcuts = {"Ctrl+1": RECORD, "Ctrl+2": MEETINGS, "Ctrl+3": TASKS, "Ctrl+4": SEARCH, "Ctrl+5": ASK,
                     "Ctrl+6": QUEUE}
        for keys, page in shortcuts.items():
            QShortcut(QKeySequence(keys), self, lambda p=page: self.nav.setCurrentRow(p))
        QShortcut(QKeySequence("Ctrl+Shift+F"), self, self.show_search)

        has_meetings = bool(svc.repo.list_meetings(limit=1))
        self.nav.setCurrentRow(MEETINGS if has_meetings else RECORD)
        self._update_job_status()

        # ---- meeting detection
        self._record_prompt: RecordPrompt | None = None
        self._stop_prompt: StopPrompt | None = None
        self._snoozed: set[str] = set()      # apps whose current call was answered "Not now"
        self._call_app: str | None = None    # the call the current recording belongs to
        self.watcher = MeetingWatcher(default_probe(svc.settings.detect_apps))
        self._watch_timer = QTimer(self, interval=WATCH_INTERVAL_MS)
        self._watch_timer.timeout.connect(self._watch)
        self._apply_detection()

        # ---- audio retention: shortly after start, then hourly
        self._retention_timer = QTimer(self, interval=3600 * 1000)
        self._retention_timer.timeout.connect(self._purge_audio)
        self._retention_timer.start()
        QTimer.singleShot(15000, self._purge_audio)

    # ================================================================== navigation
    def ask_about(self, mid: str) -> None:
        self.nav.setCurrentRow(ASK)
        self.ask_page.ask_about(mid)

    def open_meeting(self, mid: str, at: float | None = None) -> None:
        self.nav.setCurrentRow(MEETINGS)
        self.meetings_page.select(mid, at)

    def show_search(self) -> None:
        self.nav.setCurrentRow(SEARCH)
        self.search_page.focus()

    def bring_to_front(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()

    # ================================================================== recording
    def toggle_recording(self) -> None:
        if self.record_page.is_recording:
            self.record_page.stop()
        else:
            if self.record_page.start():
                hk = self.svc.settings.hotkey
                self._tray_message("Recording", f"Recording started. {hk + ' or the' if hk else 'The'} tray "
                                                f"menu stops it.")

    def _recording_changed(self, on: bool) -> None:
        self.tray.setIcon(app_icon(recording=on))
        self.setWindowIcon(app_icon(recording=on))
        self.tray.setToolTip("MeetNotes: recording" if on else "MeetNotes")
        self.setWindowTitle("● Recording | MeetNotes" if on else "MeetNotes")
        self.record_action.setText("Stop recording" if on else "Start recording")
        self.nav.item(RECORD).setText("●  Recording…" if on else "●  Record")
        self.nav.item(RECORD).setForeground(Qt.GlobalColor.red if on else self.nav.palette().text().color())

    def _recording_finished(self, mid: str) -> None:
        self._call_app = None
        if self._stop_prompt is not None:
            self._stop_prompt.dismiss()
        self.meetings_page.reload()
        if not self.isVisible() or self.isMinimized():
            self._notify_mid = mid
            self._tray_message("Recording saved",
                               "Transcribing and summarizing in the background." if
                               self.svc.settings.process_after_recording else "Saved to your meetings.")
        else:
            self.open_meeting(mid)

    # ================================================================== import
    def dragEnterEvent(self, e) -> None:
        if any(Path(u.toLocalFile()).suffix.lower() in AUDIO_EXTS for u in e.mimeData().urls()):
            e.acceptProposedAction()

    def dropEvent(self, e) -> None:
        files = [Path(u.toLocalFile()) for u in e.mimeData().urls()
                 if Path(u.toLocalFile()).suffix.lower() in AUDIO_EXTS]
        self.import_files(files)

    def import_files(self, files: list[Path]) -> None:
        last = None
        for f in files:
            try:
                folder = import_file(self.svc.settings, f)
            except Exception as e:
                QMessageBox.warning(self, "Import", f"Could not import {f.name}:\n{e}")
                continue
            self.svc.repo.ingest(folder)
            self.svc.queue.submit(folder.name, "process")
            last = folder.name
        if last:
            self.meetings_page.reload()
            self.open_meeting(last)

    # ================================================================== jobs
    def _on_job(self, job: Job) -> None:
        self.meetings_page.on_job(job)
        self.queue_page.on_job(job)
        self._update_job_status(job)
        if job.status in ("done", "failed") and (not self.isActiveWindow()):
            m = self.svc.repo.get_meeting(job.meeting_id)
            title = (m or {}).get("title") or job.meeting_id
            self._notify_mid = job.meeting_id
            if job.status == "done" and job.kind in ("process", "summarize"):
                self._tray_message("Summary ready", title)
            elif job.status == "failed":
                self._tray_message("Processing failed", f"{title}: {(job.error or '').splitlines()[0][:120]}",
                                   QSystemTrayIcon.MessageIcon.Warning)

    def _update_job_status(self, job: Job | None = None) -> None:
        active = self.svc.queue.jobs(active_only=True)
        running = next((j for j in active if j.status == "running"), None)
        if job is not None and job.status == "running":
            running = job
        if running is None:
            self.job_label.setText(f"{len(active)} waiting" if active else "")
            self.job_progress.hide()
            self.nav.item(QUEUE).setText("Queue")
            return
        m = self.svc.repo.get_meeting(running.meeting_id)
        title = ((m or {}).get("title") or running.meeting_id)[:40]
        waiting = len([j for j in active if j.status == "queued"])
        self.job_label.setText(f"{running.message or 'Processing'}: {title}"
                               + (f"  (+{waiting} waiting)" if waiting else ""))
        self.job_progress.setRange(0, 100 if running.progress else 0)
        self.job_progress.setValue(int(running.progress * 100))
        self.job_progress.show()
        self.nav.item(QUEUE).setText(f"Queue ({len(active)})")

    # ================================================================== settings / hotkey
    def open_settings(self) -> None:
        was_monitoring = self.record_page.isVisible()
        if was_monitoring:
            self.record_page.devices.stop_monitoring()
        dlg = SettingsDialog(self.svc, self)
        if dlg.exec():
            self._apply_hotkey()
            self._apply_detection()
            self.meetings_page.reload()
            QTimer.singleShot(0, self._purge_audio)
        self.record_page.devices.reload()
        self.record_page.process_check.setChecked(self.svc.settings.process_after_recording)
        if was_monitoring and not self.record_page.is_recording:
            self.record_page.devices.start_monitoring()

    def _apply_hotkey(self) -> None:
        hk = self.svc.settings.hotkey
        ok = self.hotkey.set(hk)
        self._local_hotkey = getattr(self, "_local_hotkey", None)
        if self._local_hotkey:
            self._local_hotkey.setEnabled(False)
            self._local_hotkey.deleteLater()
            self._local_hotkey = None
        if hk and not ok:
            # fall back to a shortcut that works while the app is focused
            self._local_hotkey = QShortcut(QKeySequence(hk), self, self.toggle_recording)
            if self.hotkey.error:
                self.statusBar().showMessage(f"Global hotkey unavailable: {self.hotkey.error}", 10000)
        self.record_page.record_btn.setToolTip(f"Shortcut: {hk}" if hk else "")

    # ================================================================== tray
    def _build_tray(self) -> None:
        self.tray = QSystemTrayIcon(app_icon(), self)
        self.tray.setToolTip("MeetNotes")
        menu = QMenu()
        self.record_action = QAction("Start recording", self, triggered=self.toggle_recording)
        menu.addAction(self.record_action)
        menu.addAction("Open MeetNotes", self.bring_to_front)
        menu.addAction("Copy consent message", self._copy_consent)
        menu.addSeparator()
        menu.addAction("Quit", self.quit_app)
        self._tray_menu = menu
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self._tray_activated)
        self.tray.messageClicked.connect(self._tray_message_clicked)
        if QSystemTrayIcon.isSystemTrayAvailable():
            self.tray.show()

    def _tray_activated(self, reason) -> None:
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            self.bring_to_front()

    def _tray_message(self, title: str, text: str,
                      icon=QSystemTrayIcon.MessageIcon.Information) -> None:
        if self.tray.isVisible():
            self.tray.showMessage(title, text, icon, 6000)

    def _tray_message_clicked(self) -> None:
        self.bring_to_front()
        if self._notify_mid:
            self.open_meeting(self._notify_mid)

    # ================================================================== meeting detection
    def _apply_detection(self) -> None:
        s = self.svc.settings
        self.watcher.probe = default_probe(s.detect_apps)
        self.watcher.reset()
        if s.detect_meetings:
            self._watch_timer.start()
        else:
            self._watch_timer.stop()

    def _own_mic_busy(self) -> bool:
        """macOS can't tell whose mic use it sees, so don't watch while MeetNotes itself uses the mic."""
        import sys

        return sys.platform == "darwin" and (self.record_page.is_recording or self.record_page.isVisible())

    def _watch(self) -> None:
        if self._own_mic_busy():
            self.watcher.reset()
            return
        started, ended = self.watcher.poll()
        for u in ended:
            self._call_ended(u)
        for u in started:
            self._call_started(u)

    def _call_started(self, u: MicUser) -> None:
        if self._stop_prompt is not None and self._call_app == u.key:
            self._stop_prompt.dismiss()  # the app picked the mic up again (e.g. switched devices)
            return
        if self.record_page.is_recording:
            self._call_app = self._call_app or u.key
            return
        if u.key in self._snoozed or self._record_prompt is not None:
            return
        prompt = RecordPrompt(u.name)
        prompt.record.connect(lambda title, key=u.key: self._record_from_prompt(key, title))
        prompt.dismissed.connect(lambda key=u.key: self._snoozed.add(key))
        prompt.destroyed.connect(lambda: setattr(self, "_record_prompt", None))
        self._record_prompt = prompt
        prompt.popup()

    def _record_from_prompt(self, key: str, title: str) -> None:
        if self.record_page.is_recording:
            return
        self.record_page.title_edit.setText(title)
        self.toggle_recording()
        if self.record_page.is_recording:
            self._call_app = key

    def _call_ended(self, u: MicUser) -> None:
        self._snoozed.discard(u.key)
        if self._record_prompt is not None and not self.record_page.is_recording:
            self._record_prompt.dismiss()
        if not (self.record_page.is_recording and self._call_app == u.key and self.svc.settings.auto_stop):
            return
        if self._stop_prompt is not None:
            return
        prompt = StopPrompt(u.name)
        prompt.stop.connect(lambda: self.record_page.is_recording and self.record_page.stop())
        prompt.keep.connect(lambda: setattr(self, "_call_app", None))
        prompt.destroyed.connect(lambda: setattr(self, "_stop_prompt", None))
        self._stop_prompt = prompt
        prompt.popup()

    # ================================================================== consent / retention
    def _copy_consent(self) -> None:
        QApplication.clipboard().setText(self.svc.settings.consent_message)
        self.statusBar().showMessage("Consent message copied: paste it into the meeting chat.", 8000)

    def _consent_reminder(self, _mid: str) -> None:
        if not self._call_app and self.watcher.active:
            self._call_app = next(iter(self.watcher.active))  # started by hand while a call is running
        if self.svc.settings.consent_reminder:
            QApplication.clipboard().setText(self.svc.settings.consent_message)
            self._tray_message("Recording", "Consent message copied: paste it into the meeting chat (Ctrl+V).")
            self.statusBar().showMessage("Consent message copied: paste it into the meeting chat.", 10000)

    def _purge_audio(self) -> None:
        days = self.svc.settings.delete_audio_after_days
        if days <= 0:
            return
        from ..retention import purge_old_audio

        try:
            freed = purge_old_audio(self.svc.repo, days)
        except Exception as e:  # never let housekeeping crash the app
            self.statusBar().showMessage(f"Could not delete old audio: {e}", 10000)
            return
        if freed:
            self.meetings_page.reload()
            self.statusBar().showMessage(
                f"Deleted the audio of {len(freed)} meeting(s) older than {days} days "
                f"({sum(b for _, b in freed) / 1e6:.0f} MB). Transcripts and summaries are kept.", 10000)

    # ================================================================== closing
    def closeEvent(self, e) -> None:
        if self._quitting:
            e.accept()
            return
        if self.svc.settings.close_to_tray and self.tray.isVisible():
            e.ignore()
            self.hide()
            if not self._told_about_tray:
                self._told_about_tray = True
                self._tray_message("MeetNotes is still running",
                                   "Recording and processing continue here. Right-click the tray icon to quit.")
            return
        e.ignore()
        self.quit_app()

    def quit_app(self) -> None:
        if self.record_page.is_recording:
            self.bring_to_front()
            r = QMessageBox.question(self, "Quit MeetNotes", "A recording is in progress. Stop and save it, "
                                     "then quit?", QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel)
            if r != QMessageBox.StandardButton.Yes:
                return
            self.record_page.stop()
        self._quitting = True
        self._watch_timer.stop()
        for p in (self._record_prompt, self._stop_prompt):
            if p is not None:
                p.dismiss()
        self.hotkey.clear()
        self.meetings_page.view._notes_saver.flush()
        self.meetings_page.view.player.unload()
        self.svc.queue.requeue_own()  # an unfinished job restarts next time
        self.svc.queue.stop(timeout=0.5)
        self.tray.hide()
        QTimer.singleShot(0, QApplication.instance().quit)

"""One meeting: summary, action items, transcript, speakers and notes, with audio playback."""

from __future__ import annotations

import bisect
import html
import re

from PySide6.QtCore import Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QFont, QKeySequence, QShortcut, QTextCharFormat, QTextCursor, QTextFormat
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QStackedLayout,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QTextBrowser,
    QTextEdit,
    QToolButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..llm.schema import to_markdown
from ..llm.summarizer import fmt_ts
from ..pipeline.queue import Job
from ..services import Services
from .common import (
    BUSY,
    STATUS_TEXT,
    Debouncer,
    fmt_date,
    fmt_duration,
    list_ollama_models,
    list_prompt_templates,
    muted_color,
    open_path,
    parse_ts,
    speaker_color,
)
from . import theme
from .icons import icon
from .player import AudioPlayer, meeting_tracks

_TS_CODE = re.compile(r"`\[(\d{1,2}:\d\d:\d\d)\]`")


class MeetingView(QWidget):
    meeting_changed = Signal(str)   # title/notes/speakers/tasks edited
    deleted = Signal(str)
    ask_requested = Signal(str)

    def __init__(self, svc: Services, parent: QWidget | None = None):
        super().__init__(parent)
        self.svc = svc
        self.mid: str | None = None
        self._meeting: dict | None = None
        self._starts: list[float] = []
        self._current_utt = -1
        self._loaded_folder = None
        self._filling = False

        # ---- header
        self.title_edit = QLineEdit()
        theme.set_variant(self.title_edit, "title")
        self.title_edit.setToolTip("Click to rename the meeting")
        self.title_edit.editingFinished.connect(self._title_edited)
        self.info = QLabel()
        theme.set_role(self.info, "muted")
        self.info.setContentsMargins(7, 0, 0, 0)
        self.info.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

        self.ask_btn = QToolButton(text="Ask")
        self.ask_btn.setToolTip("Ask a question about this meeting")
        self.ask_btn.clicked.connect(lambda: self.mid and self.ask_requested.emit(self.mid))
        self.copy_btn = QToolButton(text="Share")
        self.copy_btn.setToolTip("Copy, email or export this meeting")
        theme.menu_button(self.copy_btn, self._build_share_menu())
        self.process_btn = QToolButton(text="Process")
        self.process_btn.setToolTip("Transcribe or summarize again")
        theme.menu_button(self.process_btn, self._build_process_menu())
        self.folder_btn = QToolButton()
        self.folder_btn.setToolTip("Open the meeting folder")
        self.folder_btn.clicked.connect(lambda: self.mid and open_path(self.svc.repo.folder(self.mid)))
        self.delete_btn = QToolButton()
        self.delete_btn.setToolTip("Delete this meeting")
        self.delete_btn.clicked.connect(self._delete)
        for b in (self.ask_btn, self.copy_btn):
            theme.set_variant(b, "tonal")
        for b in (self.folder_btn, self.delete_btn):
            theme.set_variant(b, "icon")
        for b in (self.ask_btn, self.copy_btn, self.process_btn):
            b.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self._header_icons()
        theme.notifier.changed.connect(lambda _t: (self._header_icons(), self.refresh()))

        head = QHBoxLayout()
        titles = QVBoxLayout()
        titles.setSpacing(0)
        titles.addWidget(self.title_edit)
        titles.addWidget(self.info)
        head.addLayout(titles, 1)
        head.setSpacing(6)
        for b in (self.ask_btn, self.copy_btn, self.process_btn, self.folder_btn, self.delete_btn):
            head.addWidget(b, 0, Qt.AlignmentFlag.AlignTop)

        # ---- status banner (processing / failed / not processed yet)
        self.banner = QFrame()
        self.banner.setProperty("banner", "info")
        self.banner_label = QLabel()
        self.banner_label.setWordWrap(True)
        self.banner_progress = QProgressBar()
        self.banner_progress.setMaximumWidth(220)
        self.banner_progress.setTextVisible(False)
        self.banner_btn = QPushButton()
        self.banner_btn.clicked.connect(self._banner_action)
        theme.set_variant(self.banner_btn, "text")
        bl = QHBoxLayout(self.banner)
        bl.setContentsMargins(16, 6, 8, 6)
        bl.addWidget(self.banner_label, 1)
        bl.addWidget(self.banner_progress)
        bl.addWidget(self.banner_btn)
        self.banner.hide()
        self._banner_job: Job | None = None
        self._banner_mode = ""

        # ---- tabs
        self.tabs = QTabWidget()
        self.summary_view = QTextBrowser()
        self.summary_view.setOpenLinks(False)
        self.summary_view.anchorClicked.connect(self._link)
        self.tabs.addTab(self.summary_view, "Summary")

        self.tasks_tree = QTreeWidget()
        self.tasks_tree.setHeaderLabels(["Done", "Task", "Owner", "Due", "Priority", "At"])
        self.tasks_tree.setRootIsDecorated(False)
        self.tasks_tree.setWordWrap(True)
        hdr = self.tasks_tree.header()
        hdr.setStretchLastSection(False)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for c in (0, 2, 3, 4, 5):
            hdr.setSectionResizeMode(c, QHeaderView.ResizeMode.ResizeToContents)
        self.tasks_tree.itemChanged.connect(self._task_toggled)
        self.tasks_tree.itemDoubleClicked.connect(self._task_double_clicked)
        self.tabs.addTab(self.tasks_tree, "Action items")

        transcript_tab = QWidget()
        self.transcript_view = QTextBrowser()
        self.transcript_view.setOpenLinks(False)
        self.transcript_view.anchorClicked.connect(self._link)
        self.find_edit = QLineEdit(placeholderText="Find in transcript (Enter for next)")
        self.find_edit.addAction(icon("search"), QLineEdit.ActionPosition.LeadingPosition)
        self.find_edit.returnPressed.connect(self._find_next)
        self.follow_check = QCheckBox("Follow playback")
        self.follow_check.setChecked(True)
        tl = QVBoxLayout(transcript_tab)
        tl.setContentsMargins(0, 12, 0, 0)
        tbar = QHBoxLayout()
        tbar.addWidget(self.find_edit, 1)
        tbar.addWidget(self.follow_check)
        tl.addLayout(tbar)
        tl.addWidget(self.transcript_view)
        self.tabs.addTab(transcript_tab, "Transcript")
        self._transcript_tab = transcript_tab

        speakers_tab = QWidget()
        self.speakers_table = QTableWidget(0, 4)
        self.speakers_table.setHorizontalHeaderLabels(["Detected as", "Name", "Talk time", ""])
        self.speakers_table.verticalHeader().hide()
        sh = self.speakers_table.horizontalHeader()
        sh.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for c in (0, 2, 3):
            sh.setSectionResizeMode(c, QHeaderView.ResizeMode.ResizeToContents)
        self.speakers_table.itemChanged.connect(self._speaker_renamed)
        sl = QVBoxLayout(speakers_tab)
        sl.setContentsMargins(0, 12, 0, 0)
        hint = QLabel("Double-click a name to change it. ▶ plays a sample so you can tell who is who. "
                      "Names update the transcript, summary and tasks instantly.")
        hint.setWordWrap(True)
        theme.set_role(hint, "muted")
        sl.addWidget(hint)
        sl.addWidget(self.speakers_table)
        self.tabs.addTab(speakers_tab, "Speakers")

        self.notes_edit = QPlainTextEdit()
        self.notes_edit.setPlaceholderText("Your own notes for this meeting. Saved automatically.")
        self._notes_saver = Debouncer(800, self._save_notes, self)
        self.notes_edit.textChanged.connect(lambda: None if self._filling else self._notes_saver.trigger())
        self.tabs.addTab(self.notes_edit, "Notes")

        self.player = AudioPlayer()
        self.player.position_changed.connect(self._playback_position)

        content = QWidget()
        cl = QVBoxLayout(content)
        cl.setContentsMargins(8, 0, 0, 0)
        cl.setSpacing(10)
        cl.addLayout(head)
        cl.addWidget(self.banner)
        cl.addWidget(self.tabs, 1)
        cl.addWidget(self.player)

        self.placeholder = QLabel("Select a meeting, or start a new recording.")
        self.placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        theme.set_role(self.placeholder, "muted")
        f = self.placeholder.font()
        f.setPixelSize(16)
        self.placeholder.setFont(f)
        self._stack = QStackedLayout(self)
        self._stack.addWidget(self.placeholder)
        self._stack.addWidget(content)

        play = QShortcut(QKeySequence(Qt.Key.Key_Space), self, self.player.toggle)
        play.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        QShortcut(QKeySequence.StandardKey.Find, self, self._focus_find).setContext(
            Qt.ShortcutContext.WidgetWithChildrenShortcut)

    # ================================================================== loading
    def show_meeting(self, mid: str | None, at: float | None = None) -> None:
        if mid != self.mid:
            self._notes_saver.flush()
            self.mid = mid
            self._current_utt = -1
            if mid is None:
                self.player.unload()
                self._loaded_folder = None
                self._stack.setCurrentIndex(0)
                return
            self.refresh(reset_scroll=True)
        if at is not None:
            self.tabs.setCurrentWidget(self._transcript_tab)
            self.player.seek(at)
            self._highlight(self._utt_at(at), scroll=True)

    def refresh(self, reset_scroll: bool = False) -> None:
        if not self.mid:
            return
        m = self.svc.repo.get_meeting(self.mid)
        if m is None:
            self.show_meeting(None)
            return
        self._meeting = m
        self._stack.setCurrentIndex(1)
        scrolls = [] if reset_scroll else [w.verticalScrollBar().value() for w in
                                           (self.summary_view, self.transcript_view)]
        self._filling = True
        try:
            if not self.title_edit.hasFocus():
                self.title_edit.setText(m["title"] or m["id"])
                self.title_edit.setCursorPosition(0)  # show the start of long titles
            self._fill_info(m)
            self._fill_summary(m)
            self._fill_tasks()
            self._fill_transcript()
            self._fill_speakers()
            if not self.notes_edit.hasFocus() or reset_scroll:
                self.notes_edit.setPlainText(m.get("notes") or "")
            recording = m["status"] == "recording"
            self.notes_edit.setReadOnly(recording)
            if recording:
                self.notes_edit.setPlaceholderText("Notes typed on the Record page are saved here when you stop.")
        finally:
            self._filling = False
        for w, v in zip((self.summary_view, self.transcript_view), scrolls):
            w.verticalScrollBar().setValue(v)

        folder = self.svc.repo.folder(self.mid)
        if self._loaded_folder != folder or not self.player.has_audio:
            self.player.load(None if m["status"] == "recording" else folder)
            self._loaded_folder = folder if m["status"] != "recording" else None
        active = self.svc.queue.jobs(active_only=True, meeting_id=self.mid, limit=1)
        self._update_banner(active[0] if active else None)
        busy = m["status"] in BUSY
        self.delete_btn.setEnabled(m["status"] != "recording")
        self.process_btn.setEnabled(not busy)
        has_audio = bool(meeting_tracks(folder))
        for a in self._needs_audio:
            a.setEnabled(has_audio)
            a.setToolTip("" if has_audio else "The audio was deleted (Settings → Storage)")
        self.ask_btn.setEnabled(m["status"] not in ("recording",) and self.svc.repo.transcript_count(self.mid) > 0)

    def _fill_info(self, m: dict) -> None:
        bits = [fmt_date(m.get("started_at"), with_year=True), fmt_duration(m.get("duration_sec")),
                STATUS_TEXT.get(m["status"], m["status"] or "")]
        if m.get("whisper_model") or m.get("llm_model"):
            bits.append(" · ".join(x for x in (m.get("whisper_model"), m.get("llm_model")) if x))
        if m.get("source_file"):
            bits.append("imported")
        self.info.setText("  ·  ".join(b for b in bits if b))

    def _fill_summary(self, m: dict) -> None:
        summary = self.svc.repo.summary(self.mid)
        if summary is None:
            msg = {"recording": "Recording in progress…", "transcribing": "Transcribing…",
                   "summarizing": "Writing the summary…", "queued": "Waiting to be processed…",
                   "error": "Processing failed. See the message above."}.get(m["status"],
                                                                         "No summary yet.")
            self.summary_view.setHtml(f"<p style='color:{muted_color()}'>{html.escape(msg)}</p>")
            self.copy_btn.setEnabled(False)
            return
        self.copy_btn.setEnabled(True)
        md = to_markdown(summary)
        md = md.split("\n", 2)[2] if md.startswith("# ") else md  # the header already shows the title
        # mark done action items, in order
        done = [bool(a["done"]) for a in self.svc.repo.action_items(meeting_id=self.mid)]
        it = iter(done)

        def tick(match: re.Match) -> str:
            return "- [x] " if next(it, False) else "- [ ] "

        md = re.sub(r"^- \[ \] ", tick, md, flags=re.M)
        md = _TS_CODE.sub(lambda mm: f"[{mm.group(1)}](t:{parse_ts(mm.group(1))})", md)
        self.summary_view.setMarkdown(md)

    def _fill_tasks(self) -> None:
        self.tasks_tree.blockSignals(True)
        self.tasks_tree.clear()
        for a in self.svc.repo.action_items(meeting_id=self.mid):
            item = QTreeWidgetItem(["", a["task"], a["owner"] or "—", a["due"] or "", a["priority"] or "",
                                    a["timestamp"] or ""])
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(0, Qt.CheckState.Checked if a["done"] else Qt.CheckState.Unchecked)
            item.setData(0, Qt.ItemDataRole.UserRole, a["id"])
            if a["done"]:
                _strike(item)
            if a["timestamp"]:
                item.setToolTip(5, "Double-click to play this moment")
            self.tasks_tree.addTopLevelItem(item)
        self.tasks_tree.blockSignals(False)
        n_open = sum(1 for i in range(self.tasks_tree.topLevelItemCount())
                     if self.tasks_tree.topLevelItem(i).checkState(0) == Qt.CheckState.Unchecked)
        self.tabs.setTabText(1, f"Action items ({n_open})" if n_open else "Action items")

    def _fill_transcript(self) -> None:
        utts = self.svc.repo.transcript(self.mid)
        self._starts = [u.start for u in utts]
        self._current_utt = -1
        if not utts:
            self.transcript_view.setHtml(f"<p style='color:{muted_color()}'>No transcript yet.</p>")
            return
        colors: dict[str, str] = {}
        muted = muted_color()
        parts = []
        for u in utts:
            c = colors.setdefault(u.speaker, speaker_color(len(colors)))
            parts.append(
                f"<p style='margin-bottom:6px'><a href='t:{u.start}' style='color:{muted};text-decoration:none'>"
                f"{fmt_ts(u.start)}</a>&nbsp;&nbsp;<b style='color:{c}'>{html.escape(u.speaker)}</b>"
                f"&nbsp;&nbsp;{html.escape(u.text)}</p>"
            )
        self.transcript_view.setHtml("".join(parts))

    def _fill_speakers(self) -> None:
        t = self.speakers_table
        t.blockSignals(True)
        t.setRowCount(0)
        for row, s in enumerate(self.svc.repo.speakers(self.mid)):
            t.insertRow(row)
            label = QTableWidgetItem(s["label"])
            label.setFlags(label.flags() & ~Qt.ItemFlag.ItemIsEditable)
            label.setForeground(QColor(speaker_color(row)))
            name = QTableWidgetItem(s["name"])
            name.setData(Qt.ItemDataRole.UserRole, s["label"])
            talk = QTableWidgetItem(f"{fmt_duration(s['seconds'])}  ({s['turns']} turns)")
            talk.setFlags(talk.flags() & ~Qt.ItemFlag.ItemIsEditable)
            t.setItem(row, 0, label)
            t.setItem(row, 1, name)
            t.setItem(row, 2, talk)
            btn = QToolButton(text="▶ Sample")
            btn.clicked.connect(lambda _=False, lbl=s["label"]: self._play_sample(lbl))
            t.setCellWidget(row, 3, btn)
        t.blockSignals(False)

    # ================================================================== banner
    def on_job(self, job: Job) -> None:
        if job.meeting_id == self.mid:
            self._update_banner(job if job.status in ("queued", "running") else None)

    def _update_banner(self, job: Job | None) -> None:
        m = self._meeting or {}
        self._banner_job = job
        kind = "info"
        if job is not None:
            self._banner_mode = "cancel"
            waiting = job.status == "queued"
            self.banner_label.setText("Waiting for other meetings to finish processing…" if waiting
                                      else f"{job.message or 'Processing'}…".replace("……", "…"))
            self.banner_progress.setVisible(True)
            self.banner_progress.setRange(0, 0 if waiting or not job.progress else 100)
            self.banner_progress.setValue(int(job.progress * 100))
            self.banner_btn.setText("Cancel")
            self.banner_btn.setVisible(True)
        elif m.get("status") == "error":
            self._banner_mode = "retry"
            err = (m.get("error") or "Unknown error").strip().splitlines()[0]
            self.banner_label.setText(f"<b>Processing failed:</b> {html.escape(err)}")
            last = self.svc.queue.jobs(meeting_id=self.mid, limit=1)
            self.banner_label.setToolTip(last[0].error if last and last[0].error else "")
            self.banner_progress.setVisible(False)
            self.banner_btn.setText("Retry")
            self.banner_btn.setVisible(True)
            kind = "error"
        elif m.get("status") == "recorded":
            self._banner_mode = "process"
            self.banner_label.setText("This recording hasn't been transcribed yet.")
            self.banner_progress.setVisible(False)
            self.banner_btn.setText("Process now")
            self.banner_btn.setVisible(True)
        elif m.get("status") == "recording":
            self._banner_mode = ""
            kind = "recording"
            self.banner_label.setText("● Recording in progress. Stop it on the Record page.")
            self.banner_progress.setVisible(False)
            self.banner_btn.setVisible(False)
        else:
            self.banner.hide()
            return
        if self.banner.property("banner") != kind:
            self.banner.setProperty("banner", kind)
            for w in (self.banner, self.banner_label):
                w.style().unpolish(w)
                w.style().polish(w)
        self.banner.show()

    def _banner_action(self) -> None:
        if self._banner_mode == "cancel" and self._banner_job:
            self.svc.queue.cancel(self._banner_job.id)
        elif self._banner_mode == "retry":
            last = self.svc.queue.jobs(meeting_id=self.mid, limit=1)
            kind = last[0].kind if last and last[0].status == "failed" else "process"
            opts = last[0].options if last and last[0].status == "failed" else {}
            self._submit(kind, **opts)
        elif self._banner_mode == "process":
            self._submit("process")

    # ================================================================== actions
    def _build_process_menu(self) -> QMenu:
        menu = QMenu(self)
        menu.setToolTipsVisible(True)
        self._needs_audio = [
            menu.addAction("Transcribe and summarize again", lambda: self._reprocess()),
            menu.addAction("Transcribe again with a known number of speakers…", self._reprocess_with_count),
        ]
        menu.addSeparator()
        menu.addAction("Summarize again", lambda: self._submit("summarize"))
        self._model_menu = menu.addMenu("Summarize with model")
        self._model_menu.aboutToShow.connect(self._fill_model_menu)
        self._template_menu = menu.addMenu("Summarize with template")
        self._template_menu.aboutToShow.connect(self._fill_template_menu)
        return menu

    def _fill_model_menu(self) -> None:
        self._model_menu.clear()
        models = list_ollama_models(self.svc.settings.ollama_host)
        if not models:
            self._model_menu.addAction("Ollama isn't running").setEnabled(False)
        for name in models:
            a = self._model_menu.addAction(name, lambda n=name: self._submit("summarize", model=n))
            a.setCheckable(True)
            a.setChecked(name == (self._meeting or {}).get("llm_model"))

    def _fill_template_menu(self) -> None:
        self._template_menu.clear()
        for name in list_prompt_templates(self.svc.settings.data_dir):
            self._template_menu.addAction(name, lambda n=name: self._submit("summarize", template=n))

    def _reprocess(self, **opts) -> None:
        if self.svc.repo.speaker_names(self.mid):
            r = QMessageBox.question(self, "Transcribe again",
                                     "Transcribing again detects speakers from scratch, so your speaker names "
                                     "for this meeting will be reset. Continue?")
            if r != QMessageBox.StandardButton.Yes:
                return
        self._submit("process", **opts)

    def _reprocess_with_count(self) -> None:
        n, ok = QInputDialog.getInt(self, "Number of speakers",
                                    "How many people spoke, not counting you?", 2, 1, 20)
        if ok:
            self._reprocess(speakers=n)

    def _submit(self, kind: str, **opts) -> None:
        if not self.mid:
            return
        self.svc.queue.submit(self.mid, kind, **opts)
        self.refresh()
        self.meeting_changed.emit(self.mid)

    def _header_icons(self) -> None:
        self.ask_btn.setIcon(icon("auto_awesome", "onSecondaryContainer"))
        self.copy_btn.setIcon(icon("share", "onSecondaryContainer"))
        self.process_btn.setIcon(icon("sync", "primary"))
        self.folder_btn.setIcon(icon("folder_open", "onSurfaceVariant"))
        self.delete_btn.setIcon(icon("delete", "onSurfaceVariant"))

    # ------------------------------------------------------------------ share / export
    def _build_share_menu(self) -> QMenu:
        menu = QMenu(self)
        menu.addAction("Copy summary (Markdown)", self._copy_summary)
        menu.addAction("Copy follow-up email", self._copy_email)
        menu.addAction("Email follow-up…", self._mail_email)
        menu.addSeparator()
        menu.addAction("Export as Word document…", lambda: self._export("docx"))
        menu.addAction("Export as Markdown…", lambda: self._export("md"))
        return menu

    def _flash(self, text: str) -> None:
        self.copy_btn.setText(text.replace(" ✓", ""))
        self.copy_btn.setIcon(icon("check", "onSecondaryContainer"))
        QTimer.singleShot(1500, lambda: (self.copy_btn.setText("Share"), self._header_icons()))

    def _doc(self):
        from ..export import load_doc

        self._notes_saver.flush()  # include notes typed a moment ago
        return load_doc(self.svc.repo, self.mid)

    def _email(self):
        from ..export import followup_email

        me = self.svc.settings.my_name
        return followup_email(self._doc(), "" if me == "You" else me)

    def _copy_summary(self) -> None:
        from ..export import to_markdown as export_markdown

        if not self.mid:
            return
        QApplication.clipboard().setText(export_markdown(self._doc(), transcript=False))
        self._flash("Copied ✓")

    def _copy_email(self) -> None:
        from PySide6.QtCore import QMimeData

        if not self.mid:
            return
        mail = self._email()
        data = QMimeData()
        data.setText(f"Subject: {mail.subject}\n\n{mail.text}")
        data.setHtml(mail.html)  # pastes formatted into Outlook / Gmail
        QApplication.clipboard().setMimeData(data)
        self._flash("Copied ✓")

    def _mail_email(self) -> None:
        from PySide6.QtGui import QDesktopServices

        if self.mid:
            QDesktopServices.openUrl(QUrl(self._email().mailto(), QUrl.ParsingMode.TolerantMode))

    def _export(self, fmt: str) -> None:
        from pathlib import Path

        from PySide6.QtWidgets import QFileDialog

        from ..export import safe_filename, to_docx
        from ..export import to_markdown as export_markdown

        if not self.mid:
            return
        doc = self._doc()
        start = next((p for p in (Path.home() / "Documents", Path.home()) if p.is_dir()))
        filt = "Word document (*.docx)" if fmt == "docx" else "Markdown (*.md)"
        path, _ = QFileDialog.getSaveFileName(self, "Export meeting", str(start / f"{safe_filename(doc.title)}.{fmt}"),
                                              filt)
        if not path:
            return
        try:
            if fmt == "docx":
                to_docx(doc, Path(path))
            else:
                Path(path).write_text(export_markdown(doc), encoding="utf-8")
        except OSError as e:
            QMessageBox.warning(self, "Export", f"Could not save the file:\n{e}")
            return
        self._flash("Saved ✓")
        open_path(Path(path))

    def _delete(self) -> None:
        if not self.mid:
            return
        if any(j.status == "running" for j in self.svc.queue.jobs(active_only=True, meeting_id=self.mid)):
            QMessageBox.information(self, "Delete meeting", "This meeting is being processed. Cancel that first.")
            return
        title = self.title_edit.text()
        r = QMessageBox.warning(self, "Delete meeting",
                                f"Delete “{title}”?\n\nThe audio, transcript, summary and notes are removed "
                                "from disk. This can't be undone.",
                                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                                QMessageBox.StandardButton.Cancel)
        if r != QMessageBox.StandardButton.Yes:
            return
        mid = self.mid
        for j in self.svc.queue.jobs(active_only=True, meeting_id=mid):
            self.svc.queue.cancel(j.id)
        self.player.unload()  # release file handles before deleting (Windows)
        self._loaded_folder = None
        self.mid = None
        try:
            self.svc.repo.delete_meeting(mid)
        except OSError as e:
            QMessageBox.critical(self, "Delete meeting", f"Some files could not be deleted:\n{e}")
        self._stack.setCurrentIndex(0)
        self.deleted.emit(mid)

    def _title_edited(self) -> None:
        if self._filling or not self.mid or not self._meeting:
            return
        new = self.title_edit.text().strip()
        if new and new != (self._meeting.get("title") or ""):
            self.svc.repo.set_title(self.mid, new)
            self._meeting["title"] = new
            self.meeting_changed.emit(self.mid)
        elif not new:
            self.title_edit.setText(self._meeting.get("title") or self.mid)

    def _save_notes(self) -> None:
        if self.mid and not self.notes_edit.isReadOnly():
            self.svc.repo.set_notes(self.mid, self.notes_edit.toPlainText())

    def _task_toggled(self, item: QTreeWidgetItem, column: int) -> None:
        if column != 0:
            return
        done = item.checkState(0) == Qt.CheckState.Checked
        self.svc.repo.set_done(item.data(0, Qt.ItemDataRole.UserRole), done)
        self.refresh()
        self.meeting_changed.emit(self.mid)

    def _task_double_clicked(self, item: QTreeWidgetItem, _column: int) -> None:
        sec = parse_ts(item.text(5))
        if sec is not None:
            self.player.seek(sec, play=True)
            self._highlight(self._utt_at(sec), scroll=True)

    def _speaker_renamed(self, item: QTableWidgetItem) -> None:
        if item.column() != 1 or not self.mid:
            return
        label = item.data(Qt.ItemDataRole.UserRole)
        self.svc.repo.rename_speaker(self.mid, label, item.text())
        QTimer.singleShot(0, self.refresh)  # don't rebuild the table inside its own signal
        self.meeting_changed.emit(self.mid)

    def _play_sample(self, label: str) -> None:
        sec = self.svc.repo.speaker_sample(self.mid, label)
        if sec is not None:
            self.player.seek(sec, play=True)

    # ================================================================== playback sync
    def _link(self, url: QUrl) -> None:
        if url.scheme() == "t":
            try:
                sec = float(url.path())
            except ValueError:
                return
            self.player.seek(sec, play=True)
            self._highlight(self._utt_at(sec), scroll=False)

    def _utt_at(self, sec: float) -> int:
        return max(0, bisect.bisect_right(self._starts, sec + 0.05) - 1) if self._starts else -1

    def _playback_position(self, sec: float) -> None:
        if self.player.is_playing():
            idx = self._utt_at(sec)
            if idx != self._current_utt:
                self._highlight(idx, scroll=self.follow_check.isChecked())

    def _highlight(self, idx: int, scroll: bool) -> None:
        self._current_utt = idx
        view = self.transcript_view
        if idx < 0:
            view.setExtraSelections([])
            return
        block = view.document().findBlockByNumber(idx)
        if not block.isValid():
            return
        sel = QTextEdit.ExtraSelection()
        fmt = QTextCharFormat()
        hl = view.palette().highlight().color()
        hl.setAlpha(60)
        fmt.setBackground(hl)
        fmt.setProperty(QTextFormat.Property.FullWidthSelection, True)
        sel.format = fmt
        sel.cursor = QTextCursor(block)
        view.setExtraSelections([sel])
        if scroll:
            rect = view.document().documentLayout().blockBoundingRect(block)
            bar = view.verticalScrollBar()
            top, height = bar.value(), view.viewport().height()
            if rect.top() < top or rect.bottom() > top + height:
                bar.setValue(int(rect.top() - height / 3))

    def _focus_find(self) -> None:
        self.tabs.setCurrentWidget(self._transcript_tab)
        self.find_edit.setFocus()
        self.find_edit.selectAll()

    def _find_next(self) -> None:
        text = self.find_edit.text()
        if not text:
            return
        if not self.transcript_view.find(text):
            self.transcript_view.moveCursor(QTextCursor.MoveOperation.Start)
            self.transcript_view.find(text)


def _strike(item: QTreeWidgetItem) -> None:
    for c in range(1, item.columnCount()):
        f = QFont(item.font(c))
        f.setStrikeOut(True)
        item.setFont(c, f)
        item.setForeground(c, QColor(muted_color()))

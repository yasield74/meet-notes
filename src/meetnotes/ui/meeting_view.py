"""One meeting: the brief (summary + action items), transcript, speakers and notes, with audio playback
and a who-spoke-when timeline."""

from __future__ import annotations

import bisect
import html

from PySide6.QtCore import QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QIcon, QKeySequence, QShortcut, QTextCharFormat, QTextCursor, QTextFormat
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
    QVBoxLayout,
    QWidget,
)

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
    speaker_color,
)
from . import theme
from .brief import SpeakerTimeline, SummaryBrief, avatar, short_clock
from .icons import icon
from .player import AudioPlayer, meeting_tracks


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
        self.info.hide()  # kept for tooltips/tests; the chips below show the same facts
        self.info.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

        self.ask_btn = QToolButton(text="Ask")
        self.ask_btn.setToolTip("Ask a question about this meeting")
        self.ask_btn.clicked.connect(lambda: self.mid and self.ask_requested.emit(self.mid))
        self.copy_btn = QToolButton(text="Share")
        self.copy_btn.setToolTip("Copy, email or export this meeting")
        theme.menu_button(self.copy_btn, self._build_share_menu())
        self.more_btn = QToolButton()
        self.more_btn.setToolTip("More: process again, open folder, delete")
        self._process_menu = self._build_process_menu()
        more = QMenu(self)
        more.setToolTipsVisible(True)
        self._process_action = more.addMenu(self._process_menu)
        self._process_action.setText("Process again")
        more.addSeparator()
        more.addAction("Open folder", lambda: self.mid and open_path(self.svc.repo.folder(self.mid)))
        self._delete_action = more.addAction("Delete meeting…", self._delete)
        self.more_btn.setMenu(more)
        self.more_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        theme.set_variant(self.more_btn, "icon")
        self.more_btn.setStyleSheet("QToolButton::menu-indicator { image: none; width: 0; }")
        for b in (self.ask_btn, self.copy_btn):
            theme.set_variant(b, "tonal")
            b.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self._header_icons()
        theme.notifier.changed.connect(lambda _t: (self._header_icons(), self.refresh()))

        self.meta_row = QHBoxLayout()
        self.meta_row.setContentsMargins(6, 0, 0, 0)
        self.meta_row.setSpacing(6)
        head = QHBoxLayout()
        titles = QVBoxLayout()
        titles.setSpacing(6)
        titles.addWidget(self.title_edit)
        titles.addLayout(self.meta_row)
        head.addLayout(titles, 1)
        head.setSpacing(8)
        for b in (self.ask_btn, self.copy_btn, self.more_btn):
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
        self.brief = SummaryBrief()
        self.brief.seek.connect(lambda sec: (self.player.seek(sec, play=True),
                                             self._highlight(self._utt_at(sec), scroll=True)))
        self.brief.task_toggled.connect(self._task_toggled)
        self.tabs.addTab(self.brief, "Summary")

        transcript_tab = QWidget()
        self.transcript_view = QTextBrowser()
        self.transcript_view.setOpenLinks(False)
        self.transcript_view.anchorClicked.connect(self._link)
        self.transcript_view.setObjectName("transcript")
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
        self.speakers_table.setHorizontalHeaderLabels(["Detected as", "Name", "Share of talk time", ""])
        self.speakers_table.verticalHeader().hide()
        self.speakers_table.verticalHeader().setDefaultSectionSize(56)
        self.speakers_table.setShowGrid(False)
        self.speakers_table.setIconSize(QSize(28, 28))
        self.speakers_table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        self.speakers_table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        sh = self.speakers_table.horizontalHeader()
        sh.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        sh.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        sh.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        sh.resizeSection(2, 240)
        sh.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        sh.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.speakers_table.itemChanged.connect(self._speaker_renamed)
        sl = QVBoxLayout(speakers_tab)
        sl.setContentsMargins(0, 12, 0, 0)
        hint = QLabel("Double-click a name to change it, and play a sample to hear who is who. "
                      "New names show up in the transcript, summary and tasks right away.")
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
        self.timeline = SpeakerTimeline()
        self.player.duration_changed.connect(self.timeline.set_duration)
        self.timeline.seek.connect(lambda sec: (self.player.seek(sec, play=self.player.is_playing()),
                                                self.timeline.set_position(sec),
                                                self._highlight(self._utt_at(sec), scroll=True)))
        dock = QFrame()
        dock.setProperty("card", "player")
        dl = QVBoxLayout(dock)
        dl.setContentsMargins(16, 12, 16, 6)
        dl.setSpacing(4)
        dl.addWidget(self.timeline)
        dl.addWidget(self.player)
        self._dock = dock

        content = QWidget()
        cl = QVBoxLayout(content)
        cl.setContentsMargins(8, 0, 0, 0)
        cl.setSpacing(10)
        cl.addLayout(head)
        cl.addWidget(self.banner)
        cl.addWidget(self.tabs, 1)
        cl.addWidget(dock)

        from .common import empty_state

        self.placeholder = empty_state("event_note", "No meeting selected",
                                       "Pick a meeting on the left, or start a new recording.")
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
                                           (self.brief, self.transcript_view)]
        self._filling = True
        try:
            if not self.title_edit.hasFocus():
                self.title_edit.setText(m["title"] or m["id"])
                self.title_edit.setCursorPosition(0)  # show the start of long titles
            self._fill_info(m)
            self._fill_summary(m)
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
        for w, v in zip((self.brief, self.transcript_view), scrolls):
            QTimer.singleShot(0, lambda w=w, v=v: w.verticalScrollBar().setValue(v))

        folder = self.svc.repo.folder(self.mid)
        if self._loaded_folder != folder or not self.player.has_audio:
            self.player.load(None if m["status"] == "recording" else folder)
            self._loaded_folder = folder if m["status"] != "recording" else None
        active = self.svc.queue.jobs(active_only=True, meeting_id=self.mid, limit=1)
        self._update_banner(active[0] if active else None)
        busy = m["status"] in BUSY
        self._delete_action.setEnabled(m["status"] != "recording")
        self._process_action.setEnabled(not busy)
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
        while self.meta_row.count():
            w = self.meta_row.takeAt(0).widget()
            if w is not None:
                w.deleteLater()

        def chip(text: str, kind: str = "meta", tip: str = "") -> None:
            lbl = QLabel(text)
            lbl.setProperty("chip", kind)
            lbl.setToolTip(tip)
            self.meta_row.addWidget(lbl)

        chip(fmt_date(m.get("started_at"), with_year=True))
        if m.get("duration_sec"):
            chip(fmt_duration(m.get("duration_sec")))
        n_speakers = len(self.svc.repo.speakers(self.mid)) if m["status"] not in ("recording",) else 0
        if n_speakers:
            chip(f"{n_speakers} speaker{'s' if n_speakers != 1 else ''}")
        if m["status"] != "ready":
            chip(STATUS_TEXT.get(m["status"], m["status"] or "").lstrip("● "),
                 "error" if m["status"] == "error" else "neutral")
        if m.get("source_file"):
            chip("Imported", tip=str(m.get("source_file")))
        models = " and ".join(x for x in (m.get("whisper_model"), m.get("llm_model")) if x)
        lock = theme.glyph_png("lock", theme.current().onTertiaryContainer, 14, filled=True)
        chip(f"<img src='{lock}' width='13' height='13'>&nbsp;On this computer", "private",
             "Recorded, transcribed and summarized locally" + (f" with {models}" if models else "")
             + ". Nothing was sent to the cloud.")
        self.meta_row.addStretch(1)

    def _speaker_colors(self) -> dict[str, str]:
        """Display name -> color, in order of first appearance (same order as the Speakers tab)."""
        return {sp["name"]: speaker_color(i) for i, sp in enumerate(self.svc.repo.speakers(self.mid))}

    def _fill_summary(self, m: dict) -> None:
        summary = self.svc.repo.summary(self.mid)
        if summary is None:
            msg, ic = {"recording": ("Recording in progress. The summary is written when you stop.", "mic"),
                       "transcribing": ("Transcribing…", "graphic_eq"),
                       "summarizing": ("Writing the summary…", "auto_awesome"),
                       "queued": ("Waiting to be processed…", "hourglass_top"),
                       "error": ("Processing failed. See the message above.", "error")}.get(
                m["status"], ("No summary yet.", "summarize"))
            self.brief.set_message(msg, ic)
            self.copy_btn.setEnabled(False)
            self.tabs.setTabText(0, "Summary")
            return
        self.copy_btn.setEnabled(True)
        items = self.svc.repo.action_items(meeting_id=self.mid)
        self.brief.set_summary(summary, items, self._speaker_colors())
        n_open = sum(1 for a in items if not a["done"])
        self.tabs.setTabText(0, f"Summary · {n_open} to do" if n_open else "Summary")

    def _fill_transcript(self) -> None:
        utts = self.svc.repo.transcript(self.mid)
        self._starts = [u.start for u in utts]
        self._current_utt = -1
        if not utts:
            self.transcript_view.setHtml(f"<p style='color:{muted_color()}'>No transcript yet.</p>")
            self.timeline.set_data([], {}, 0.0)
            return
        colors = self._speaker_colors()
        muted = muted_color()
        parts = []
        prev = None
        for u in utts:
            c = colors.setdefault(u.speaker, speaker_color(len(colors)))
            ts = f"<a href='t:{u.start}' style='color:{muted};text-decoration:none;font-size:12px'>{short_clock(fmt_ts(u.start))}</a>"
            if u.speaker != prev:
                head = (f"<span style='color:{c};font-weight:600'>{html.escape(u.speaker)}</span>"
                        f"&nbsp;&nbsp;{ts}<br>")
                top = 14
            else:
                head, top = "", 2
            parts.append(f"<p style='margin-top:{top}px;margin-bottom:2px;line-height:150%'>{head}"
                         f"{html.escape(u.text)}</p>")
            prev = u.speaker
        self._timeline_data = (utts, colors)
        self.transcript_view.setHtml("".join(parts))
        self.timeline.set_data(utts, colors, self.player.duration())

    def _fill_speakers(self) -> None:
        t = self.speakers_table
        t.blockSignals(True)
        t.setRowCount(0)
        speakers = self.svc.repo.speakers(self.mid)
        total = sum(sp["seconds"] for sp in speakers) or 1.0
        for row, sp in enumerate(speakers):
            color = speaker_color(row)
            t.insertRow(row)
            label = QTableWidgetItem(sp["label"])
            label.setFlags(label.flags() & ~Qt.ItemFlag.ItemIsEditable)
            label.setForeground(QColor(color))
            label.setIcon(QIcon(avatar(sp["name"], color, 28)))
            name = QTableWidgetItem(sp["name"])
            name.setData(Qt.ItemDataRole.UserRole, sp["label"])
            name.setToolTip("Double-click to rename")
            t.setItem(row, 0, label)
            t.setItem(row, 1, name)
            share = sp["seconds"] / total
            cell = QWidget()
            cl = QVBoxLayout(cell)
            cl.setContentsMargins(0, 8, 16, 8)
            cl.setSpacing(4)
            txt = QLabel(f"{share:.0%}  ·  {fmt_duration(sp['seconds'])}, {sp['turns']} turns")
            theme.set_role(txt, "muted")
            bar = QProgressBar()
            bar.setRange(0, 1000)
            bar.setValue(int(share * 1000))
            bar.setTextVisible(False)
            bar.setFixedHeight(6)
            bar.setStyleSheet(f"QProgressBar::chunk {{ background: {color}; border-radius: 3px; }}")
            cl.addWidget(txt)
            cl.addWidget(bar)
            t.setCellWidget(row, 2, cell)
            btn = QToolButton(text="Sample")
            btn.setIcon(icon("play_circle", "primary"))
            btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            btn.setToolTip("Play a few seconds of this speaker")
            btn.clicked.connect(lambda _=False, lbl=sp["label"]: self._play_sample(lbl))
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
        self.more_btn.setIcon(icon("more_vert"))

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

    def _task_toggled(self, item_id: int, done: bool) -> None:
        self.svc.repo.set_done(item_id, done)
        QTimer.singleShot(0, self.refresh)  # don't rebuild the card inside its own signal
        self.meeting_changed.emit(self.mid)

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
        self.timeline.set_position(sec)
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


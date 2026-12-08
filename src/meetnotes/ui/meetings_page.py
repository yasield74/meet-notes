"""Library: searchable meeting list on the left, the selected meeting on the right."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLineEdit,
    QMenu,
    QPushButton,
    QSplitter,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..pipeline.process import AUDIO_EXTS
from ..pipeline.queue import Job
from ..services import Services
from . import theme
from .common import BUSY, STATUS_TEXT, Debouncer, fmt_date, fmt_duration, headline, open_path, status_color
from .icons import icon
from .list_items import TwoLineDelegate, date_group, header_item, set_row
from .meeting_view import MeetingView
FILE_FILTER = "Audio or video (" + " ".join(f"*{e}" for e in sorted(AUDIO_EXTS)) + ")"


class MeetingsPage(QWidget):
    import_requested = Signal(list)  # list[Path]

    def __init__(self, svc: Services, parent: QWidget | None = None):
        super().__init__(parent)
        self.svc = svc

        self.search = QLineEdit(placeholderText="Search meetings")
        self.search.setToolTip("Searches titles, summaries and transcripts")
        self.search.setClearButtonEnabled(True)
        theme.set_variant(self.search, "search")
        self._search_icon = self.search.addAction(icon("search"), QLineEdit.ActionPosition.LeadingPosition)
        self._search_debounce = Debouncer(250, self.reload, self)
        self.search.textChanged.connect(self._search_debounce.trigger)
        self.import_btn = QPushButton("Import")
        self.import_btn.setIcon(icon("upload_file", "onSecondaryContainer"))
        self.import_btn.setToolTip("Process an existing recording (mp4, m4a, mp3, wav…). You can also drop "
                                   "files onto the window.")
        self.import_btn.clicked.connect(self._pick_files)

        self.list = QTreeWidget()
        self.list.setHeaderLabels(["Meeting", "Date", "Length", "Tasks"])
        self.list.setRootIsDecorated(False)
        self.list.setHeaderHidden(True)
        self.list.setMouseTracking(True)
        self.list.setItemDelegate(TwoLineDelegate(self.list, 68))
        for c in (1, 2, 3):
            self.list.setColumnHidden(c, True)
        h = self.list.header()
        h.setStretchLastSection(False)
        h.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for c in (1, 2, 3):
            h.setSectionResizeMode(c, QHeaderView.ResizeMode.ResizeToContents)
        self.list.currentItemChanged.connect(self._selected)
        self.list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self._context_menu)

        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 8, 0)
        ll.setSpacing(12)
        ll.addWidget(headline("Meetings"))
        top = QHBoxLayout()
        top.addWidget(self.search, 1)
        top.addWidget(self.import_btn)
        ll.addLayout(top)
        from PySide6.QtWidgets import QStackedWidget

        from .common import empty_state

        self._list_stack = QStackedWidget()
        self._list_stack.addWidget(self.list)
        self._empty = empty_state("mic", "No meetings yet",
                                  "Record your next call, or import an existing recording.")
        self._no_hits = empty_state("search", "Nothing found", "Try other words, or clear the search.")
        self._list_stack.addWidget(self._empty)
        self._list_stack.addWidget(self._no_hits)
        ll.addWidget(self._list_stack)

        self.view = MeetingView(svc)
        self.view.meeting_changed.connect(lambda _mid: self.reload())
        self.view.deleted.connect(lambda _mid: self.reload())

        split = QSplitter()
        split.addWidget(left)
        split.addWidget(self.view)
        split.setStretchFactor(0, 0)
        split.setStretchFactor(1, 1)
        split.setSizes([400, 900])
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(split)

        self._refresh_debounce = Debouncer(300, self._refresh_after_job, self)
        self._job_meetings: set[str] = set()
        self._last_job_state: dict[int, tuple] = {}
        self.reload()

    # ------------------------------------------------------------------ list
    def reload(self) -> None:
        current = self.current_id()
        q = self.search.text().strip() or None
        self.list.blockSignals(True)
        self.list.clear()
        restore = None
        group = None
        meetings = self.svc.repo.list_meetings(query=q)
        for m in meetings:
            g = date_group(m["started_at"])
            if g != group and not q:  # search results are ranked, not grouped
                self.list.addTopLevelItem(header_item(g))
                group = g
            status = m["status"] or ""
            it = QTreeWidgetItem([m["title"] or m["id"], fmt_date(m["started_at"]),
                                  fmt_duration(m["duration_sec"]), str(m["open_tasks"] or "")])
            it.setData(0, Qt.ItemDataRole.UserRole, m["id"])
            bits = [fmt_date(m["started_at"]), fmt_duration(m["duration_sec"])]
            if status == "error":
                bits.append("Failed")
            if status not in ("ready", "error"):
                bits.append(STATUS_TEXT.get(status, status).lstrip("● "))
            set_row(it, title=m["title"] or m["id"], supporting="  ·  ".join(b for b in bits if b),
                    dot=status_color(status), italic=status in BUSY,
                    badge=str(m["open_tasks"]) if m["open_tasks"] else "")
            tip = STATUS_TEXT.get(status, status)
            if m.get("tldr"):
                tip += "\n\n" + m["tldr"]
            if m["open_tasks"]:
                tip += f"\n\n{m['open_tasks']} open action item{'s' if m['open_tasks'] > 1 else ''}"
            it.setToolTip(0, tip)
            self.list.addTopLevelItem(it)
            if m["id"] == current:
                restore = it
        self.list.blockSignals(False)
        self._list_stack.setCurrentWidget(self.list if meetings else (self._no_hits if q else self._empty))
        if restore is not None:
            self.list.setCurrentItem(restore)
            self.view.refresh()
        elif current is not None and q is None:
            self.view.show_meeting(None)  # deleted

    def current_id(self) -> str | None:
        it = self.list.currentItem()
        return it.data(0, Qt.ItemDataRole.UserRole) if it else None

    def select(self, mid: str, at: float | None = None) -> None:
        if self.search.text():
            self.search.blockSignals(True)
            self.search.clear()
            self.search.blockSignals(False)
            self.reload()
        for i in range(self.list.topLevelItemCount()):
            it = self.list.topLevelItem(i)
            if it.data(0, Qt.ItemDataRole.UserRole) == mid:
                self.list.blockSignals(True)
                self.list.setCurrentItem(it)
                self.list.blockSignals(False)
                self.list.scrollToItem(it)
                break
        self.view.show_meeting(mid, at)

    def _selected(self, item: QTreeWidgetItem | None, _prev) -> None:
        if item is not None and item.data(0, Qt.ItemDataRole.UserRole) is None:
            return  # a date header
        self.view.show_meeting(item.data(0, Qt.ItemDataRole.UserRole) if item else None)

    def _context_menu(self, pos) -> None:
        item = self.list.itemAt(pos)
        if not item:
            return
        mid = item.data(0, Qt.ItemDataRole.UserRole)
        if mid is None:
            return
        menu = QMenu(self)
        menu.addAction("Summarize again", lambda: self.svc.queue.submit(mid, "summarize") and self.reload())
        menu.addAction("Transcribe and summarize again", lambda: (self.select(mid), self.view._reprocess()))
        menu.addSeparator()
        menu.addAction("Open folder", lambda: open_path(self.svc.repo.folder(mid)))
        menu.addAction("Delete…", lambda: (self.select(mid), self.view._delete()))
        menu.exec(self.list.viewport().mapToGlobal(pos))

    # ------------------------------------------------------------------ jobs
    def on_job(self, job: Job) -> None:
        self.view.on_job(job)
        # rebuild the list/view only when a job changes state or stage, not on every progress tick
        key = (job.status, job.message)
        if self._last_job_state.get(job.id) != key:
            self._last_job_state[job.id] = key
            self._job_meetings.add(job.meeting_id)
            self._refresh_debounce.trigger()

    def _refresh_after_job(self) -> None:
        self._job_meetings.clear()
        self.reload()

    # ------------------------------------------------------------------ import
    def _pick_files(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(self, "Import recordings", str(Path.home()), FILE_FILTER)
        if files:
            self.import_requested.emit([Path(f) for f in files])

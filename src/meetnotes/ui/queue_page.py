"""Processing queue: what is running, waiting, finished or failed."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QHBoxLayout,
    QHeaderView,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..pipeline.queue import Job
from ..services import Services
from . import theme
from .common import Debouncer, fmt_date, headline, status_color

KIND_TEXT = {"process": "Transcribe + summarize", "transcribe": "Transcribe", "summarize": "Summarize"}


class QueuePage(QWidget):
    open_meeting = Signal(str, object)

    def __init__(self, svc: Services, parent: QWidget | None = None):
        super().__init__(parent)
        self.svc = svc
        self._items: dict[int, QTreeWidgetItem] = {}
        self._titles: dict[str, str] = {}

        self.show_all = theme.chip("Show finished jobs", checked=True)
        self.show_all.toggled.connect(self.reload)
        self.cancel_btn = QPushButton("Cancel job")
        theme.set_variant(self.cancel_btn, "outlined")
        self.cancel_btn.clicked.connect(self._cancel)
        self.retry_btn = QPushButton("Run again")
        self.retry_btn.clicked.connect(self._retry)

        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["#", "Meeting", "Job", "Status", "Progress", "Queued", "Message"])
        self.tree.setRootIsDecorated(False)
        h = self.tree.header()
        h.setStretchLastSection(True)
        h.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        h.resizeSection(1, 260)
        for c in (0, 2, 3, 4, 5):
            h.setSectionResizeMode(c, QHeaderView.ResizeMode.ResizeToContents)
        self.tree.currentItemChanged.connect(self._selected)
        self.tree.itemDoubleClicked.connect(
            lambda it, _c: self.open_meeting.emit(it.data(0, Qt.ItemDataRole.UserRole + 1), None))
        self.error_view = QPlainTextEdit(readOnly=True)
        self.error_view.setProperty("readOnly", True)
        self.error_view.setPlaceholderText("Select a failed job to see what went wrong.")

        top = QHBoxLayout()
        top.addWidget(self.show_all)
        top.addStretch(1)
        top.addWidget(self.retry_btn)
        top.addWidget(self.cancel_btn)
        split = QSplitter(Qt.Orientation.Vertical)
        split.addWidget(self.tree)
        split.addWidget(self.error_view)
        split.setSizes([500, 140])
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)
        lay.addWidget(headline("Processing queue"))
        lay.addLayout(top)
        lay.addWidget(split)
        self._reload_debounce = Debouncer(300, self.reload, self)
        self._selected(None, None)

    def showEvent(self, e) -> None:
        super().showEvent(e)
        self.reload()

    def reload(self) -> None:
        if not self.isVisible():
            return
        current = self._current_job_id()
        self._titles = {m["id"]: m["title"] or m["id"] for m in self.svc.repo.list_meetings()}
        self.tree.clear()
        self._items.clear()
        for job in self.svc.queue.jobs(active_only=not self.show_all.isChecked(), limit=200):
            it = QTreeWidgetItem()
            self._items[job.id] = it
            self._fill(it, job)
            self.tree.addTopLevelItem(it)
            if job.id == current:
                self.tree.setCurrentItem(it)

    def _fill(self, it: QTreeWidgetItem, job: Job) -> None:
        it.setText(0, str(job.id))
        it.setText(1, self._titles.get(job.meeting_id, job.meeting_id))
        opts = ", ".join(f"{k}: {v}" for k, v in job.options.items())
        it.setText(2, KIND_TEXT.get(job.kind, job.kind) + (f" ({opts})" if opts else ""))
        it.setText(3, job.status)
        it.setForeground(3, QColor(status_color(job.status)))
        it.setText(4, f"{job.progress:.0%}" if job.status == "running" else "")
        it.setText(5, fmt_date(job.created_at))
        it.setText(6, job.message or "")
        it.setData(0, Qt.ItemDataRole.UserRole, job)
        it.setData(0, Qt.ItemDataRole.UserRole + 1, job.meeting_id)

    def on_job(self, job: Job) -> None:
        if not self.isVisible():
            return
        it = self._items.get(job.id)
        if it is None:
            self._reload_debounce.trigger()
            return
        self._fill(it, job)
        if it is self.tree.currentItem():
            self._selected(it, None)

    def _current_job_id(self) -> int | None:
        it = self.tree.currentItem()
        job = it.data(0, Qt.ItemDataRole.UserRole) if it else None
        return job.id if job else None

    def _selected(self, item, _prev) -> None:
        job: Job | None = item.data(0, Qt.ItemDataRole.UserRole) if item else None
        self.cancel_btn.setEnabled(bool(job and job.status in ("queued", "running")))
        self.retry_btn.setEnabled(bool(job and job.status in ("failed", "cancelled", "done")))
        self.error_view.setPlainText(job.error or "" if job else "")

    def _cancel(self) -> None:
        jid = self._current_job_id()
        if jid is not None:
            self.svc.queue.cancel(jid)

    def _retry(self) -> None:
        it = self.tree.currentItem()
        job: Job | None = it.data(0, Qt.ItemDataRole.UserRole) if it else None
        if job and self.svc.repo.folder(job.meeting_id).is_dir():
            self.svc.queue.submit(job.meeting_id, job.kind, **job.options)
            self.reload()

"""Every action item across all meetings, with done checkboxes and filters."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..services import Services
from . import theme
from .common import Debouncer, fmt_date, headline, muted_color, parse_ts
from .icons import icon

PRIORITY_ORDER = {"high": 0, "medium": 1, "low": 2}


class TasksPage(QWidget):
    open_meeting = Signal(str, object)  # meeting id, seconds or None
    changed = Signal()

    def __init__(self, svc: Services, parent: QWidget | None = None):
        super().__init__(parent)
        self.svc = svc
        self.filter_edit = QLineEdit(placeholderText="Filter by task, owner or meeting")
        self.filter_edit.setClearButtonEnabled(True)
        theme.set_variant(self.filter_edit, "search")
        self.filter_edit.addAction(icon("filter_list"), QLineEdit.ActionPosition.LeadingPosition)
        self._debounce = Debouncer(200, self.reload, self)
        self.filter_edit.textChanged.connect(self._debounce.trigger)
        self.open_only = theme.chip("Open only", checked=True)
        self.open_only.toggled.connect(self.reload)
        self.mine_only = theme.chip("Mine only")
        self.mine_only.toggled.connect(self.reload)
        self.count_label = QLabel()
        theme.set_role(self.count_label, "muted")

        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Done", "Task", "Owner", "Due", "Priority", "Meeting", "Date"])
        self.tree.setRootIsDecorated(False)
        self.tree.setSortingEnabled(False)
        h = self.tree.header()
        h.setStretchLastSection(False)
        h.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for c in (0, 2, 3, 4, 6):
            h.setSectionResizeMode(c, QHeaderView.ResizeMode.ResizeToContents)
        h.setSectionResizeMode(5, QHeaderView.ResizeMode.Interactive)
        h.resizeSection(5, 220)
        self.tree.itemChanged.connect(self._toggled)
        self.tree.itemDoubleClicked.connect(self._double_clicked)

        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(self.filter_edit, 1)
        top.addSpacing(8)
        top.addWidget(self.open_only)
        top.addWidget(self.mine_only)
        top.addSpacing(8)
        top.addWidget(self.count_label)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)
        lay.addWidget(headline("Tasks"))
        lay.addLayout(top)
        from PySide6.QtWidgets import QStackedWidget

        from .common import empty_state

        self.tree.setProperty("comfortable", True)
        self._stack = QStackedWidget()
        self._stack.addWidget(self.tree)
        self._done_state = empty_state("task_alt", "All caught up",
                                       "No open action items. New ones appear here after each meeting.")
        self._none_state = empty_state("filter_list", "No matching tasks", "Try another filter.")
        self._stack.addWidget(self._done_state)
        self._stack.addWidget(self._none_state)
        lay.addWidget(self._stack, 1)
        hint = QLabel("Tick a task when it's done. Double-click a task to open its meeting at the moment it "
                      "was agreed.")
        theme.set_role(hint, "muted")
        lay.addWidget(hint)
        self._hint = hint

    def showEvent(self, e) -> None:
        super().showEvent(e)
        self.reload()

    def reload(self) -> None:
        if not self.isVisible():
            return
        me = self.svc.settings.my_name
        rows = self.svc.repo.action_items(open_only=self.open_only.isChecked(),
                                          owner=me if self.mine_only.isChecked() else None)
        q = self.filter_edit.text().strip().lower()
        if q:
            rows = [r for r in rows if q in " ".join(str(r.get(k) or "") for k in
                                                     ("task", "owner", "meeting_title", "due")).lower()]
        # yours first, then by priority; newest meetings first within that (the query's order)
        rows.sort(key=lambda r: (r["done"], (r["owner"] or "") != me, PRIORITY_ORDER.get(r["priority"], 1)))
        self.tree.blockSignals(True)
        self.tree.clear()
        muted = QColor(muted_color())
        for r in rows:
            it = QTreeWidgetItem(["", r["task"], r["owner"] or "—", r["due"] or "", (r["priority"] or "").title(),
                                  r["meeting_title"] or r["meeting_id"], fmt_date(r["meeting_started_at"])])
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(0, Qt.CheckState.Checked if r["done"] else Qt.CheckState.Unchecked)
            it.setData(0, Qt.ItemDataRole.UserRole, (r["id"], r["meeting_id"], r["timestamp"]))
            it.setToolTip(1, r["task"])
            if (r["owner"] or "") == me:
                f = it.font(2)
                f.setBold(True)
                it.setFont(2, f)
            if r["priority"] == "high":
                it.setForeground(4, QColor(theme.current().error))
            for c in (5, 6):
                it.setForeground(c, muted)
            if r["done"]:
                for c in range(1, 7):
                    f = QFont(it.font(c))
                    f.setStrikeOut(True)
                    it.setFont(c, f)
                    it.setForeground(c, muted)
            self.tree.addTopLevelItem(it)
        self.tree.blockSignals(False)
        n_open = sum(1 for r in rows if not r["done"])
        self.count_label.setText(f"{n_open} open")
        filtered = bool(q) or self.mine_only.isChecked()
        self._stack.setCurrentWidget(self.tree if rows else (self._none_state if filtered else self._done_state))
        self._hint.setVisible(bool(rows))

    def _toggled(self, item: QTreeWidgetItem, column: int) -> None:
        if column != 0:
            return
        item_id, _mid, _ts = item.data(0, Qt.ItemDataRole.UserRole)
        self.svc.repo.set_done(item_id, item.checkState(0) == Qt.CheckState.Checked)
        self.changed.emit()
        self._debounce.trigger()  # re-sort / hide after a moment, so the click doesn't feel jumpy

    def _double_clicked(self, item: QTreeWidgetItem, column: int) -> None:
        if column == 0:
            return
        _id, mid, ts = item.data(0, Qt.ItemDataRole.UserRole)
        self.open_meeting.emit(mid, parse_ts(ts))

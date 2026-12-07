"""Full-text search across every transcript; click a hit to jump to that moment."""

from __future__ import annotations

import html

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QLabel, QLineEdit, QListWidget, QListWidgetItem, QVBoxLayout, QWidget

from ..llm.summarizer import fmt_ts
from ..services import Services
from .common import Debouncer, fmt_date, muted_color

_OPEN, _CLOSE = "\x02", "\x03"


class SearchPage(QWidget):
    open_meeting = Signal(str, object)

    def __init__(self, svc: Services, parent: QWidget | None = None):
        super().__init__(parent)
        self.svc = svc
        self.query = QLineEdit(placeholderText="Search everything that was said, e.g. “budget deadline”")
        self.query.setClearButtonEnabled(True)
        f = self.query.font()
        f.setPointSizeF(f.pointSizeF() * 1.2)
        self.query.setFont(f)
        self._debounce = Debouncer(250, self.run, self)
        self.query.textChanged.connect(self._debounce.trigger)
        self.query.returnPressed.connect(self.run)
        self.results = QListWidget()
        self.results.setAlternatingRowColors(True)
        self.results.itemActivated.connect(self._open)
        self.results.itemClicked.connect(self._open)
        self.count = QLabel()
        self.count.setStyleSheet(f"color: {muted_color()};")
        lay = QVBoxLayout(self)
        lay.addWidget(self.query)
        lay.addWidget(self.count)
        lay.addWidget(self.results, 1)

    def focus(self) -> None:
        self.query.setFocus()
        self.query.selectAll()

    def run(self) -> None:
        q = self.query.text().strip()
        self.results.clear()
        if not q:
            self.count.setText("")
            return
        hits = self.svc.repo.search(q, limit=200, mark=(_OPEN, _CLOSE))
        self.count.setText(f"{len(hits)} result{'s' if len(hits) != 1 else ''}" + (" (showing the first 200)"
                                                                                  if len(hits) == 200 else ""))
        muted = muted_color()
        for h in hits:
            snippet = html.escape(h.snippet).replace(_OPEN, "<b><u>").replace(_CLOSE, "</u></b>")
            text = (f"<span style='color:{muted}'>{html.escape(h.title)} · {fmt_date(h.started_at)} · "
                    f"{fmt_ts(h.start)}</span><br><b>{html.escape(h.speaker)}:</b> {snippet}")
            item = QListWidgetItem()
            item.setData(Qt.ItemDataRole.UserRole, (h.meeting_id, h.start))
            label = QLabel(text)
            label.setTextFormat(Qt.TextFormat.RichText)
            label.setWordWrap(True)
            label.setContentsMargins(6, 4, 6, 4)
            label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            item.setSizeHint(label.sizeHint())
            self.results.addItem(item)
            self.results.setItemWidget(item, label)

    def _open(self, item: QListWidgetItem) -> None:
        mid, start = item.data(Qt.ItemDataRole.UserRole)
        self.open_meeting.emit(mid, start)

"""Full-text search across every transcript; click a hit to jump to that moment."""

from __future__ import annotations

import html

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QTextDocument
from PySide6.QtWidgets import QLabel, QLineEdit, QListWidget, QListWidgetItem, QVBoxLayout, QWidget

from ..llm.summarizer import fmt_ts
from ..services import Services
from . import theme
from .common import Debouncer, fmt_date, headline, muted_color
from .icons import icon

_OPEN, _CLOSE = "\x02", "\x03"


class SearchPage(QWidget):
    open_meeting = Signal(str, object)

    def __init__(self, svc: Services, parent: QWidget | None = None):
        super().__init__(parent)
        self.svc = svc
        self.query = QLineEdit(placeholderText="Search everything that was said, e.g. “budget deadline”")
        self.query.setClearButtonEnabled(True)
        theme.set_variant(self.query, "search")
        self.query.addAction(icon("search"), QLineEdit.ActionPosition.LeadingPosition)
        self._debounce = Debouncer(250, self.run, self)
        self.query.textChanged.connect(self._debounce.trigger)
        self.query.returnPressed.connect(self.run)
        self.results = QListWidget()
        self.results.setSpacing(2)
        self.results.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.results.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        self.results.itemActivated.connect(self._open)
        self.results.itemClicked.connect(self._open)
        self.count = QLabel()
        theme.set_role(self.count, "muted")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)
        lay.addWidget(headline("Search"))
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
            label.setContentsMargins(16, 10, 16, 10)
            label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            item.setSizeHint(self._row_size(label))
            self.results.addItem(item)
            self.results.setItemWidget(item, label)

    def _open(self, item: QListWidgetItem) -> None:
        mid, start = item.data(Qt.ItemDataRole.UserRole)
        self.open_meeting.emit(mid, start)

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        for i in range(self.results.count()):
            item = self.results.item(i)
            label = self.results.itemWidget(item)
            if label is not None:
                item.setSizeHint(self._row_size(label))

    def _row_size(self, label: QLabel) -> QSize:
        """Height of a word-wrapped rich-text row at the list's current width."""
        width = max(200, self.results.viewport().width() - 8)
        m = label.contentsMargins()
        doc = QTextDocument()
        doc.setDefaultFont(label.font())
        doc.setDocumentMargin(0)
        doc.setHtml(label.text())
        doc.setTextWidth(width - m.left() - m.right())
        return QSize(width, int(doc.size().height()) + m.top() + m.bottom() + 16)  # + item padding (QSS)

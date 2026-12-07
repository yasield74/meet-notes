"""M3 list items for QTreeWidget/QListWidget rows: headline + supporting text, leading dot or icon,
trailing badge. Rows keep their normal item data; this only changes how they are drawn."""

from __future__ import annotations

from PySide6.QtCore import QModelIndex, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath
from PySide6.QtWidgets import QStyle, QStyledItemDelegate, QStyleOptionViewItem

from . import theme

ROLE = Qt.ItemDataRole.UserRole + 7   # dict: title, supporting, dot (color), badge, italic, icon


def set_row(item, column: int = 0, **data) -> None:
    item.setData(column, ROLE, data)


class TwoLineDelegate(QStyledItemDelegate):
    def __init__(self, parent=None, height: int = 64, three_line: bool = False):
        super().__init__(parent)
        self.height = height
        self.three_line = three_line

    def sizeHint(self, option: QStyleOptionViewItem, index: QModelIndex) -> QSize:
        return QSize(option.rect.width(), self.height)

    def paint(self, p: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        data = index.data(ROLE) or {}
        t = theme.current()
        r = QRectF(option.rect).adjusted(4, 2, -4, -2)
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        path = QPainterPath()
        path.addRoundedRect(r, 12, 12)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        if selected:
            p.fillPath(path, QColor(t.secondaryContainer))
        elif option.state & QStyle.StateFlag.State_MouseOver:
            c = QColor(t.onSurface)
            c.setAlphaF(0.08)
            p.fillPath(path, c)

        x = r.left() + 16
        if data.get("icon"):
            from .icons import icon

            icon(data["icon"], data.get("dot") or t.onSurfaceVariant).paint(
                p, QRectF(x, r.center().y() - 12, 24, 24).toRect())
            x += 40
        elif data.get("dot"):
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(data["dot"]))
            p.drawEllipse(QRectF(x, r.center().y() - 5, 10, 10))
            x += 26

        right = r.right() - 16
        badge = data.get("badge")
        if badge:
            f = QFont(option.font)
            f.setPixelSize(12)
            f.setWeight(QFont.Weight.Bold)
            p.setFont(f)
            w = max(22, p.fontMetrics().horizontalAdvance(badge) + 14)
            b = QRectF(right - w, r.center().y() - 11, w, 22)
            bp = QPainterPath()
            bp.addRoundedRect(b, 11, 11)
            p.fillPath(bp, QColor(t.tertiaryContainer))
            p.setPen(QColor(t.onTertiaryContainer))
            p.drawText(b, Qt.AlignmentFlag.AlignCenter, badge)
            right = b.left() - 12

        on = QColor(t.onSecondaryContainer if selected else t.onSurface)
        sub = QColor(t.onSecondaryContainer if selected else t.onSurfaceVariant)
        f = QFont(option.font)
        f.setPixelSize(15)
        f.setItalic(bool(data.get("italic")))
        p.setFont(f)
        fm = p.fontMetrics()
        title = fm.elidedText(data.get("title") or index.data() or "", Qt.TextElideMode.ElideRight,
                              int(right - x))
        supporting = data.get("supporting") or ""
        lines_h = fm.height() + (18 if supporting else 0)
        top = r.center().y() - lines_h / 2
        p.setPen(on)
        p.drawText(QRectF(x, top, right - x, fm.height()), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   title)
        if supporting:
            f2 = QFont(option.font)
            f2.setPixelSize(13)
            p.setFont(f2)
            p.setPen(sub)
            text = p.fontMetrics().elidedText(supporting, Qt.TextElideMode.ElideRight, int(right - x))
            p.drawText(QRectF(x, top + fm.height() + 1, right - x, 18),
                       Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, text)
        p.restore()

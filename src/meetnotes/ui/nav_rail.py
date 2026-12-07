"""Material 3 navigation rail: icon in a pill-shaped indicator, label underneath, optional badge."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath
from PySide6.QtWidgets import QSizePolicy, QWidget

from . import theme
from .icons import icon

RAIL_WIDTH = 88
ITEM_HEIGHT = 64
INDICATOR = QSize(56, 32)


@dataclass
class _Item:
    icon: str
    label: str
    badge: str = ""
    alert: bool = False           # red icon (e.g. recording)
    action: Callable[[], None] | None = None   # bottom actions (Settings) aren't pages


class NavRail(QWidget):
    currentRowChanged = Signal(int)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.items: list[_Item] = []
        self.actions: list[_Item] = []
        self._current = -1
        self._hover: tuple[str, int] | None = None
        self._pressed: tuple[str, int] | None = None
        self.setFixedWidth(RAIL_WIDTH)
        self.setMouseTracking(True)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.top_margin = 12

    # ------------------------------------------------------------------ API (QListWidget-like)
    def add_item(self, icon_name: str, label: str) -> int:
        self.items.append(_Item(icon_name, label))
        self.update()
        return len(self.items) - 1

    def add_action(self, icon_name: str, label: str, callback: Callable[[], None]) -> None:
        self.actions.append(_Item(icon_name, label, action=callback))
        self.update()

    def currentRow(self) -> int:
        return self._current

    def setCurrentRow(self, row: int) -> None:
        if row == self._current or not 0 <= row < len(self.items):
            return
        self._current = row
        self.update()
        self.currentRowChanged.emit(row)

    def set_label(self, row: int, label: str) -> None:
        self.items[row].label = label
        self.update()

    def set_badge(self, row: int, badge: str) -> None:
        self.items[row].badge = badge
        self.update()

    def set_alert(self, row: int, on: bool) -> None:
        self.items[row].alert = on
        self.update()

    def sizeHint(self) -> QSize:
        return QSize(RAIL_WIDTH, self.top_margin + ITEM_HEIGHT * (len(self.items) + len(self.actions)) + 24)

    # ------------------------------------------------------------------ geometry
    def _rect(self, kind: str, i: int) -> QRectF:
        if kind == "item":
            y = self.top_margin + i * ITEM_HEIGHT
        else:
            y = self.height() - 12 - (len(self.actions) - i) * ITEM_HEIGHT
        return QRectF(0, y, RAIL_WIDTH, ITEM_HEIGHT)

    def _hit(self, pos) -> tuple[str, int] | None:
        for kind, seq in (("item", self.items), ("action", self.actions)):
            for i in range(len(seq)):
                if self._rect(kind, i).contains(pos):
                    return kind, i
        return None

    # ------------------------------------------------------------------ events
    def mouseMoveEvent(self, e) -> None:
        hit = self._hit(e.position())
        if hit != self._hover:
            self._hover = hit
            self.update()
            item = None if hit is None else (self.items if hit[0] == "item" else self.actions)[hit[1]]
            self.setToolTip(item.label if item and hit[0] == "action" else "")

    def leaveEvent(self, e) -> None:
        self._hover = None
        self.update()

    def mousePressEvent(self, e) -> None:
        if e.button() == Qt.MouseButton.LeftButton:
            self._pressed = self._hit(e.position())
            self.update()

    def mouseReleaseEvent(self, e) -> None:
        hit = self._hit(e.position())
        pressed, self._pressed = self._pressed, None
        self.update()
        if hit is None or hit != pressed:
            return
        kind, i = hit
        if kind == "item":
            self.setCurrentRow(i)
        elif self.actions[i].action:
            self.actions[i].action()

    # ------------------------------------------------------------------ painting
    def paintEvent(self, e) -> None:
        t = theme.current()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        for kind, seq in (("item", self.items), ("action", self.actions)):
            for i, item in enumerate(seq):
                self._paint_item(p, t, kind, i, item)
        p.end()

    def _paint_item(self, p: QPainter, t: theme.Theme, kind: str, i: int, item: _Item) -> None:
        r = self._rect(kind, i)
        selected = kind == "item" and i == self._current
        ind = QRectF(r.center().x() - INDICATOR.width() / 2, r.top() + 4, INDICATOR.width(), INDICATOR.height())
        path = QPainterPath()
        path.addRoundedRect(ind, INDICATOR.height() / 2, INDICATOR.height() / 2)
        if selected:
            p.fillPath(path, QColor(t.secondaryContainer))
        if self._hover == (kind, i) or self._pressed == (kind, i):
            layer = QColor(t.onSecondaryContainer if selected else t.onSurface)
            layer.setAlphaF(0.10 if self._pressed == (kind, i) else 0.08)
            p.fillPath(path, layer)

        color = (t.error if item.alert else t.onSecondaryContainer if selected else t.onSurfaceVariant)
        ic = icon(item.icon, color, filled=selected or item.alert)
        icon_rect = QRectF(ind.center().x() - 12, ind.center().y() - 12, 24, 24).toRect()
        ic.paint(p, icon_rect)

        if item.badge:
            f = QFont(self.font())
            f.setPixelSize(11)
            f.setBold(True)
            p.setFont(f)
            w = max(16, p.fontMetrics().horizontalAdvance(item.badge) + 8)
            badge = QRectF(icon_rect.right() - 6, icon_rect.top() - 4, w, 16)
            bp = QPainterPath()
            bp.addRoundedRect(badge, 8, 8)
            p.fillPath(bp, QColor(t.error))
            p.setPen(QColor(t.onError))
            p.drawText(badge, Qt.AlignmentFlag.AlignCenter, item.badge)

        f = QFont(self.font())
        f.setPixelSize(12)
        f.setWeight(QFont.Weight.Bold if selected else QFont.Weight.DemiBold)
        p.setFont(f)
        p.setPen(QColor(t.error if item.alert else t.onSurface if selected else t.onSurfaceVariant))
        label = QRectF(r.left() + 2, ind.bottom() + 4, r.width() - 4, 18)
        text = p.fontMetrics().elidedText(item.label, Qt.TextElideMode.ElideRight, int(label.width()))
        p.drawText(label, Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop, text)

"""The meeting "brief": the summary as M3 cards, plus the speaker timeline.

SummaryBrief      scrollable cards (summary hero, action items, decisions, key points, questions, risks,
                  next topics) that reflow into one or two columns with the width.
SpeakerTimeline   one lane per speaker showing who spoke when; click to jump, follows playback.
avatar()          a round initials badge in a speaker's color.
"""

from __future__ import annotations

import html
import re

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from . import theme
from .icons import icon

TWO_COLUMNS_AT = 880   # px of viewport width


def parse_clock(text: str | None) -> float | None:
    if not text:
        return None
    m = re.fullmatch(r"\s*(?:(\d+):)?(\d{1,2}):(\d\d)\s*", text)
    if not m:
        return None
    h, mnt, s = (int(x) if x else 0 for x in m.groups())
    return h * 3600 + mnt * 60 + s


def short_clock(text: str) -> str:
    """'00:01:05' -> '1:05' (hours only when needed)."""
    sec = parse_clock(text)
    if sec is None:
        return text
    h, rem = divmod(int(sec), 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def initials(name: str) -> str:
    parts = [p for p in re.split(r"[\s_\-]+", name.strip()) if p]
    if not parts:
        return "?"
    if len(parts) == 1:
        return parts[0][0].upper()
    if parts[-1].isdigit():                       # "Speaker 2" -> "S2"
        return parts[0][0].upper() + parts[-1][:2]
    return (parts[0][0] + parts[-1][0]).upper()


def avatar(name: str, color: str, size: int = 24) -> QPixmap:
    """Round initials badge, drawn at 2x for sharp high-DPI rendering."""
    scale = 2
    pm = QPixmap(size * scale, size * scale)
    pm.setDevicePixelRatio(scale)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
    c = QColor(color)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(c)
    p.drawEllipse(QRectF(0, 0, size, size))
    f = QFont()
    f.setPixelSize(max(8, int(size * 0.42)))
    f.setWeight(QFont.Weight.DemiBold)
    p.setFont(f)
    p.setPen(QColor("#ffffff") if c.lightnessF() < 0.62 else QColor("#1b1b1f"))
    p.drawText(QRectF(0, 0, size, size), Qt.AlignmentFlag.AlignCenter, initials(name))
    p.end()
    return pm


def _label(text: str, role: str | None = None, rich: bool = False) -> QLabel:
    lbl = QLabel(text)
    lbl.setWordWrap(True)
    lbl.setTextFormat(Qt.TextFormat.RichText if rich else Qt.TextFormat.PlainText)
    lbl.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
    if role:
        theme.set_role(lbl, role)
    return lbl


def _chip(text: str, kind: str = "neutral") -> QLabel:
    lbl = QLabel(text)
    lbl.setProperty("chip", kind)
    return lbl


def _linkify(text: str) -> tuple[str, bool]:
    """Escape text; turn [hh:mm:ss] references into links. Returns (html, had_links)."""
    out, last, found = [], 0, False
    for m in re.finditer(r"`?\[(\d{1,2}:\d\d:\d\d)\]`?", text):
        out.append(html.escape(text[last:m.start()]))
        out.append(f"<a href='t:{parse_clock(m.group(1))}'>{short_clock(m.group(1))}</a>")
        last, found = m.end(), True
    out.append(html.escape(text[last:]))
    return "".join(out), found


class _Section(QFrame):
    """Card with a tonal icon badge, a title and a count."""

    def __init__(self, icon_name: str, title: str, count: int | None = None, tone: str = "secondary"):
        super().__init__()
        self.setProperty("card", "low")
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(20, 16, 20, 18)
        self.lay.setSpacing(10)
        head = QHBoxLayout()
        head.setSpacing(12)
        badge = QLabel()
        badge.setProperty("iconBadge", tone)
        badge.setFixedSize(36, 36)
        badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        role = {"secondary": "onSecondaryContainer", "tertiary": "onTertiaryContainer",
                "error": "onErrorContainer", "primary": "onPrimaryContainer"}[tone]
        badge.setPixmap(icon(icon_name, role).pixmap(20, 20))
        head.addWidget(badge)
        head.addWidget(_label(title, "title"), 1)
        if count:
            head.addWidget(_chip(str(count), "count"))
        self.lay.addLayout(head)
        self.lay.addSpacing(2)

    def add_bullet(self, text: str, icon_name: str, color_role: str, on_link) -> None:
        row = QHBoxLayout()
        row.setSpacing(12)
        ic = QLabel()
        ic.setPixmap(icon(icon_name, color_role).pixmap(18, 18))
        ic.setFixedWidth(18)
        ic.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignHCenter)
        ic.setContentsMargins(0, 2, 0, 0)
        body, links = _linkify(text)
        lbl = _label(body, "body", rich=True)
        if links:
            lbl.linkActivated.connect(on_link)
        row.addWidget(ic, 0, Qt.AlignmentFlag.AlignTop)
        row.addWidget(lbl, 1)
        self.lay.addLayout(row)


class _TaskRow(QWidget):
    def __init__(self, item: dict, owner_color: str | None, on_toggle, on_seek):
        super().__init__()
        self.item_id = item["id"]
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 2, 0, 2)
        lay.setSpacing(12)
        self.check = QCheckBox()
        self.check.setChecked(bool(item["done"]))
        self.check.setToolTip("Mark as done" if not item["done"] else "Mark as not done")
        self.check.toggled.connect(lambda on: on_toggle(self.item_id, on))
        lay.addWidget(self.check, 0, Qt.AlignmentFlag.AlignTop)

        col = QVBoxLayout()
        col.setSpacing(6)
        if item["done"]:
            task = _label(f"<s>{html.escape(item['task'])}</s>", "muted", rich=True)
            task.setToolTip("Done")
        else:
            task = _label(item["task"], "body")
        col.addWidget(task)
        meta = QHBoxLayout()
        meta.setSpacing(6)
        if item.get("owner"):
            who = QWidget()
            wl = QHBoxLayout(who)
            wl.setContentsMargins(0, 0, 0, 0)
            wl.setSpacing(6)
            av = QLabel()
            av.setPixmap(avatar(item["owner"], owner_color or theme.current().outline, 20))
            wl.addWidget(av)
            wl.addWidget(_label(item["owner"], "label"))
            meta.addWidget(who)
            meta.addSpacing(4)
        if item.get("due"):
            meta.addWidget(_chip(f"Due {item['due']}", "neutral"))
        pr = (item.get("priority") or "").lower()
        if pr in ("high", "low"):
            meta.addWidget(_chip(pr.title() + " priority", "error" if pr == "high" else "neutral"))
        sec = parse_clock(item.get("timestamp"))
        if sec is not None:
            b = QToolButton(text=short_clock(item["timestamp"]))
            b.setIcon(icon("play_circle", "primary"))
            b.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            b.setToolTip("Play the moment this was agreed")
            theme.set_variant(b, "chip-link")
            b.clicked.connect(lambda _=False, s=sec: on_seek(s))
            meta.addWidget(b)
        meta.addStretch(1)
        if meta.count() > 1:
            col.addLayout(meta)
        lay.addLayout(col, 1)


class SummaryBrief(QScrollArea):
    seek = Signal(float)
    task_toggled = Signal(int, bool)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._body = QWidget()
        self._body.setObjectName("briefBody")
        self.setWidget(self._body)
        outer = QVBoxLayout(self._body)
        outer.setContentsMargins(0, 16, 6, 16)
        outer.setSpacing(16)
        self._hero_slot = QVBoxLayout()
        outer.addLayout(self._hero_slot)
        cols = QHBoxLayout()
        cols.setSpacing(16)
        self._colbox = cols
        self._cols = [QVBoxLayout(), QVBoxLayout()]
        for c in self._cols:
            c.setSpacing(16)
            c.setAlignment(Qt.AlignmentFlag.AlignTop)
            cols.addLayout(c, 1)
        outer.addLayout(cols)
        outer.addStretch(1)
        self._cards: list[QWidget] = []
        self._ncols = 0
        self._message: QLabel | None = None
        self.text = ""   # plain-text rendering, for tests and accessibility

    # ------------------------------------------------------------------ content
    def _clear(self) -> None:
        for lay in (self._hero_slot, *self._cols):
            while lay.count():
                w = lay.takeAt(0).widget()
                if w is not None:
                    w.deleteLater()
        self._cards = []
        self._ncols = 0

    def set_message(self, text: str, icon_name: str = "summarize") -> None:
        self._clear()
        self.text = text
        box = QWidget()
        bl = QVBoxLayout(box)
        bl.setContentsMargins(0, 48, 0, 0)
        bl.setSpacing(12)
        ic = QLabel()
        ic.setPixmap(icon(icon_name, "onSurfaceVariant").pixmap(40, 40))
        ic.setAlignment(Qt.AlignmentFlag.AlignCenter)
        msg = _label(text, "muted")
        msg.setAlignment(Qt.AlignmentFlag.AlignCenter)
        bl.addWidget(ic)
        bl.addWidget(msg)
        self._hero_slot.addWidget(box)

    def set_summary(self, summary, items: list[dict], colors: dict[str, str]) -> None:
        """summary: MeetingSummary; items: repo action items (with id/done); colors: name -> color."""
        self._clear()
        lines: list[str] = []
        link = self._on_link

        hero = QFrame()
        hero.setProperty("card", "hero")
        hl = QVBoxLayout(hero)
        hl.setContentsMargins(24, 20, 24, 22)
        hl.setSpacing(10)
        top = QHBoxLayout()
        top.setSpacing(8)
        ic = QLabel()
        ic.setPixmap(icon("auto_awesome", "onPrimaryContainer", filled=True).pixmap(18, 18))
        top.addWidget(ic)
        top.addWidget(_label("Summary", "overline"), 1)
        hl.addLayout(top)
        tl = _label(summary.tldr or "", "lead")
        tl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        hl.addWidget(tl)
        self._hero_slot.addWidget(hero)
        lines.append(summary.tldr or "")

        if items:
            n_open = sum(1 for a in items if not a["done"])
            sec = _Section("checklist", "Action items", n_open or None, "primary")
            for a in items:
                sec.lay.addWidget(_TaskRow(a, colors.get(a.get("owner") or ""), self._toggle, self.seek.emit))
                lines.append(f"[{'x' if a['done'] else ' '}] {a['task']}")
            self._cards.append(sec)
        groups = [
            (summary.decisions, "flag", "Decisions", "tertiary", "check_circle", "tertiary"),
            (summary.key_points, "lightbulb", "Key points", "secondary", "arrow_forward", "onSurfaceVariant"),
            (summary.open_questions, "help", "Open questions", "secondary", "help", "onSurfaceVariant"),
            (summary.risks_blockers, "warning", "Risks and blockers", "error", "warning", "error"),
            (summary.next_meeting_topics, "event", "Next meeting", "secondary", "arrow_forward", "onSurfaceVariant"),
        ]
        for entries, ic_name, title, tone, bullet, bullet_role in groups:
            if not entries:
                continue
            sec = _Section(ic_name, title, len(entries) if len(entries) > 1 else None, tone)
            for e in entries:
                sec.add_bullet(e, bullet, bullet_role, link)
                lines.append(e)
            self._cards.append(sec)
        self.text = "\n".join(lines)
        self._reflow(force=True)

    # ------------------------------------------------------------------ layout
    def _reflow(self, force: bool = False) -> None:
        n = 2 if self.viewport().width() >= TWO_COLUMNS_AT else 1
        if n == self._ncols and not force:
            return
        self._ncols = n
        self._colbox.setStretch(1, 1 if n == 2 else 0)
        self._colbox.setSpacing(16 if n == 2 else 0)
        for c in self._cols:
            while c.count():
                c.takeAt(0)
        width = max(200, (self.viewport().width() - 16 * (n - 1)) // n)
        heights = [0] * n
        for card in self._cards:
            lay = card.layout()
            h = lay.totalHeightForWidth(width) if lay.hasHeightForWidth() else card.sizeHint().height()
            i = heights.index(min(heights))
            self._cols[i].addWidget(card)
            heights[i] += h + 16

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        self._reflow()

    # ------------------------------------------------------------------ actions
    def _on_link(self, href: str) -> None:
        if href.startswith("t:"):
            try:
                self.seek.emit(float(href[2:]))
            except ValueError:
                pass

    def _toggle(self, item_id: int, done: bool) -> None:
        self.task_toggled.emit(item_id, done)


class SpeakerTimeline(QWidget):
    """Lanes of who spoke when. Click or drag to seek; hover shows who and when."""

    seek = Signal(float)
    LANE, GAP, GUTTER = 8, 6, 92

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._speakers: list[tuple[str, str]] = []           # (name, color)
        self._segs: list[tuple[int, float, float]] = []       # (lane, start, end)
        self._duration = 0.0
        self._pos = -1.0
        self._hover_x: float | None = None

    def set_data(self, utterances, colors: dict[str, str], duration: float) -> None:
        order: list[str] = []
        for u in utterances:
            if u.speaker not in order:
                order.append(u.speaker)
        self._speakers = [(n, colors.get(n, theme.current().outline)) for n in order]
        lane = {n: i for i, n in enumerate(order)}
        self._segs = [(lane[u.speaker], u.start, u.end) for u in utterances]
        self._duration = max(duration, max((u.end for u in utterances), default=0.0))
        self.setVisible(bool(self._segs))
        self.updateGeometry()
        self.update()

    def set_duration(self, sec: float) -> None:
        if self._segs and sec > 0:
            self._duration = max(sec, max(e for _, _, e in self._segs))
            self.update()

    def set_position(self, sec: float) -> None:
        self._pos = sec
        self.update()

    def sizeHint(self) -> QSize:
        n = max(1, len(self._speakers))
        return QSize(400, n * self.LANE + (n - 1) * self.GAP + 8)

    def minimumSizeHint(self) -> QSize:
        return QSize(200, self.sizeHint().height())

    def _track(self) -> QRectF:
        return QRectF(self.GUTTER, 4, max(1.0, self.width() - self.GUTTER - 4), self.height() - 8)

    def _x(self, sec: float) -> float:
        r = self._track()
        return r.left() + r.width() * (sec / self._duration if self._duration else 0)

    def _sec(self, x: float) -> float:
        r = self._track()
        return max(0.0, min(self._duration, (x - r.left()) / r.width() * self._duration))

    def paintEvent(self, _e) -> None:
        if not self._segs:
            return
        t = theme.current()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = self._track()
        f = QFont(self.font())
        f.setPixelSize(12)
        f.setWeight(QFont.Weight.DemiBold)
        p.setFont(f)
        fm = p.fontMetrics()
        for i, (name, color) in enumerate(self._speakers):
            y = r.top() + i * (self.LANE + self.GAP)
            p.setPen(QColor(color))
            p.drawText(QRectF(0, y - 5, self.GUTTER - 12, self.LANE + 10),
                       Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                       fm.elidedText(name, Qt.TextElideMode.ElideRight, self.GUTTER - 14))
            lane = QPainterPath()
            lane.addRoundedRect(QRectF(r.left(), y, r.width(), self.LANE), self.LANE / 2, self.LANE / 2)
            p.fillPath(lane, QColor(t.surfaceContainerHighest))
        for lane_i, start, end in self._segs:
            name, color = self._speakers[lane_i]
            y = r.top() + lane_i * (self.LANE + self.GAP)
            x0, x1 = self._x(start), self._x(end)
            seg = QPainterPath()
            seg.addRoundedRect(QRectF(x0, y, max(3.0, x1 - x0), self.LANE), self.LANE / 2, self.LANE / 2)
            p.fillPath(seg, QColor(color))
        if self._hover_x is not None:
            c = QColor(t.onSurface)
            c.setAlphaF(0.35)
            p.setPen(c)
            p.drawLine(QPointF(self._hover_x, 0), QPointF(self._hover_x, self.height()))
        if self._pos >= 0 and self._duration:
            x = self._x(self._pos)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(t.primary))
            p.drawRoundedRect(QRectF(x - 1.5, 0, 3, self.height()), 1.5, 1.5)
        p.end()

    def _at(self, x: float, y: float) -> str | None:
        sec = self._sec(x)
        r = self._track()
        lane = int((y - r.top()) // (self.LANE + self.GAP))
        for li, s, e in self._segs:
            if li == lane and s <= sec <= e:
                return self._speakers[li][0]
        return None

    def mouseMoveEvent(self, e) -> None:
        x = e.position().x()
        if x >= self.GUTTER:
            self._hover_x = x
            sec = self._sec(x)
            who = self._at(x, e.position().y())
            m, s = divmod(int(sec), 60)
            h, m = divmod(m, 60)
            stamp = f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"
            self.setToolTip(f"{who} · {stamp}" if who else stamp)
            if e.buttons() & Qt.MouseButton.LeftButton:
                self.seek.emit(sec)
        else:
            self._hover_x = None
        self.update()

    def leaveEvent(self, e) -> None:
        self._hover_x = None
        self.update()
        super().leaveEvent(e)

    def mousePressEvent(self, e) -> None:
        if e.button() == Qt.MouseButton.LeftButton and e.position().x() >= self.GUTTER and self._duration:
            self.seek.emit(self._sec(e.position().x()))

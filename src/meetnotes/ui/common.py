"""Small shared widgets and formatting helpers for the desktop UI."""

from __future__ import annotations

import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QObject, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QIcon, QKeySequence, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QSizePolicy, QWidget

from ..audio.devices import level_to_meter

STATUS_TEXT = {
    "recording": "● Recording",
    "recorded": "Recorded",
    "queued": "Queued",
    "transcribing": "Transcribing…",
    "transcribed": "Transcribed",
    "summarizing": "Summarizing…",
    "ready": "Ready",
    "error": "Error",
}
BUSY = {"recording", "queued", "transcribing", "summarizing"}


# ---------------------------------------------------------------- formatting
def fmt_duration(sec: float | None) -> str:
    if not sec:
        return ""
    sec = int(sec)
    if sec < 60:
        return f"{sec} s"
    h, m = divmod(sec // 60, 60)
    return f"{h} h {m:02d} min" if h else f"{m} min"


def fmt_clock(sec: float) -> str:
    sec = max(0, int(sec))
    h, rem = divmod(sec, 3600)
    return f"{h}:{rem // 60:02d}:{rem % 60:02d}" if h else f"{rem // 60}:{rem % 60:02d}"


def key_text(keys: str) -> str:
    """A shortcut as this OS writes it: 'Ctrl+T' is ⌘T on macOS."""
    return QKeySequence(keys).toString(QKeySequence.SequenceFormat.NativeText)


def fmt_date(iso: str | None, with_year: bool = False) -> str:
    if not iso:
        return ""
    try:
        d = datetime.fromisoformat(iso)
    except ValueError:
        return iso
    today = datetime.now().date()
    if d.date() == today:
        return f"Today {d:%H:%M}"
    if (today - d.date()).days == 1:
        return f"Yesterday {d:%H:%M}"
    if with_year or d.year != today.year:
        return f"{d:%a %b %d %Y, %H:%M}".replace(" 0", " ")
    return f"{d:%a %b %d, %H:%M}".replace(" 0", " ")


def parse_ts(ts: str | None) -> float | None:
    """'00:01:05' or '1:05' -> seconds."""
    if not ts:
        return None
    try:
        parts = [float(p) for p in ts.strip().strip("[]").split(":")]
    except ValueError:
        return None
    sec = 0.0
    for p in parts:
        sec = sec * 60 + p
    return sec


def is_dark() -> bool:
    from . import theme

    return theme.current().dark


_SPEAKER_HUES = [250, 30, 150, 300, 0, 190, 75, 330, 110, 220]


def speaker_color(index: int) -> str:
    """A readable color for the n-th speaker, harmonized with the M3 theme (light and dark)."""
    from . import theme

    return theme.current().custom(_SPEAKER_HUES[index % len(_SPEAKER_HUES)], 52)


def muted_color() -> str:
    from . import theme

    return theme.current().on_surface_variant


def status_color(status: str) -> str:
    from . import theme

    return theme.current().status_color(status)


def open_path(path: Path) -> None:
    """Open a folder or file with the system's default app."""
    if sys.platform == "win32":
        os.startfile(str(path))  # noqa: S606
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path)])


# ---------------------------------------------------------------- icons
def app_icon(recording: bool = False, size: int = 64) -> QIcon:
    """Drawn in code so the app needs no image files: a speech bubble, red dot when recording."""
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    s = size / 64
    bubble = QPainterPath()
    bubble.addRoundedRect(QRectF(4 * s, 6 * s, 56 * s, 40 * s), 12 * s, 12 * s)
    tail = QPainterPath()
    tail.moveTo(16 * s, 44 * s)
    tail.lineTo(14 * s, 58 * s)
    tail.lineTo(30 * s, 44 * s)
    bubble = bubble.united(tail)
    from . import theme

    p.fillPath(bubble, QColor(theme.current().primary if theme._current else "#6750A4"))
    p.setPen(QPen(QColor("white"), 4 * s, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    for i, h in enumerate((8, 18, 12, 22, 10)):  # a little waveform
        x = (17 + i * 7.5) * s
        p.drawLine(int(x), int((26 - h / 2) * s), int(x), int((26 + h / 2) * s))
    if recording:
        p.setPen(QPen(QColor("white"), 3 * s))
        p.setBrush(QColor("#d93025"))
        p.drawEllipse(QRectF(36 * s, 32 * s, 26 * s, 26 * s))
    p.end()
    return QIcon(pm)


def dot_icon(color: str, size: int = 12) -> QIcon:
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setBrush(QColor(color))
    p.setPen(Qt.PenStyle.NoPen)
    p.drawEllipse(1, 1, size - 2, size - 2)
    p.end()
    return QIcon(pm)


# ---------------------------------------------------------------- widgets
class LevelMeter(QWidget):
    """Horizontal audio level bar (dBFS scale) with a short peak hold."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._value = 0.0
        self._peak = 0.0
        self._peak_age = 0
        self.setMinimumHeight(10)
        self.setMaximumHeight(10)
        self.setMinimumWidth(80)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_rms(self, rms: float) -> None:
        v = level_to_meter(rms)
        self._value = v
        if v >= self._peak:
            self._peak, self._peak_age = v, 0
        else:
            self._peak_age += 1
            if self._peak_age > 20:
                self._peak = max(v, self._peak - 0.02)
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        from . import theme

        t = theme.current()
        r = QRectF(self.rect()).adjusted(0, 2, 0, -2)  # an M3 linear-progress-style track
        radius = r.height() / 2
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(t.secondaryContainer))
        p.drawRoundedRect(r, radius, radius)
        if self._value > 0:
            color = t.primary if self._value < 0.8 else t.tertiary if self._value < 0.95 else t.error
            p.setBrush(QColor(color))
            p.drawRoundedRect(QRectF(r.x(), r.y(), max(r.height(), r.width() * self._value), r.height()),
                              radius, radius)
        if self._peak > 0.02:
            p.setBrush(QColor(t.onSurfaceVariant))
            x = r.x() + r.width() * self._peak
            p.drawRoundedRect(QRectF(min(x, r.right() - 3), r.y(), 3, r.height()), 1.5, 1.5)
        p.end()


class Debouncer(QObject):
    """Calls `fn` once, `ms` after the last `trigger()`."""

    fired = Signal()

    def __init__(self, ms: int, fn, parent: QObject | None = None):
        super().__init__(parent)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(ms)
        self._timer.timeout.connect(fn)

    def trigger(self) -> None:
        self._timer.start()

    def flush(self) -> None:
        if self._timer.isActive():
            self._timer.stop()
            self._timer.timeout.emit()


def list_ollama_models(host: str) -> list[str]:
    try:
        import ollama

        resp = ollama.Client(host=host, timeout=3).list()
        return sorted(m.model for m in resp.models)
    except Exception:
        return []


def list_prompt_templates(data_dir: Path) -> list[str]:
    from importlib import resources

    names = {p.name[:-3] for p in resources.files("meetnotes.llm.prompts").iterdir()
             if p.name.endswith(".md") and p.name != "merge.md"}
    custom = data_dir / "prompts"
    if custom.is_dir():
        names |= {p.stem for p in custom.glob("*.md") if p.stem != "merge"}
    return sorted(names)


# ---------------------------------------------------------------- M3 building blocks
def headline(text: str, role: str = "headline"):
    """Page title (M3 headline-small)."""
    from PySide6.QtWidgets import QLabel

    from .theme import set_role

    return set_role(QLabel(text), role)


def card(title: str | None = None, kind: str = "low", margins: int = 16):
    """An M3 card (filled 'low' surface, 12px corners); returns (frame, inner layout)."""
    from PySide6.QtWidgets import QFrame, QVBoxLayout

    from .theme import set_role

    frame = QFrame()
    frame.setProperty("card", kind)
    lay = QVBoxLayout(frame)
    lay.setContentsMargins(margins, margins - 4 if title else margins, margins, margins)
    lay.setSpacing(8)
    if title:
        from PySide6.QtWidgets import QLabel

        lay.addWidget(set_role(QLabel(title), "title"))
    return frame, lay


def empty_state(icon_name: str, title: str, text: str = "", action=None):
    """M3-style empty state: large icon in a tonal circle, a title, a hint and an optional button.
    action: (label, callback) or None."""
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QLabel, QPushButton, QVBoxLayout, QWidget

    from .icons import icon
    from .theme import set_role, set_variant

    w = QWidget()
    lay = QVBoxLayout(w)
    lay.setSpacing(12)
    lay.addStretch(2)
    badge = QLabel()
    badge.setProperty("iconBadge", "empty")
    badge.setFixedSize(80, 80)
    badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
    badge.setPixmap(icon(icon_name, "primary").pixmap(36, 36))
    lay.addWidget(badge, 0, Qt.AlignmentFlag.AlignHCenter)
    lay.addSpacing(4)
    t = set_role(QLabel(title), "title-large")
    t.setAlignment(Qt.AlignmentFlag.AlignCenter)
    lay.addWidget(t)
    if text:
        h = set_role(QLabel(text), "muted")
        h.setWordWrap(True)
        h.setAlignment(Qt.AlignmentFlag.AlignCenter)
        # A wrapped label placed with an alignment gets its one-line height, which crops the text:
        # give it a fixed width and the height that width needs.
        h.ensurePolished()
        width = min(380, max(240, h.fontMetrics().horizontalAdvance(text) // 2 + 40))
        h.setFixedWidth(width)
        h.setMinimumHeight(h.heightForWidth(width) + 2)
        lay.addWidget(h, 0, Qt.AlignmentFlag.AlignHCenter)
    if action:
        b = QPushButton(action[0])
        set_variant(b, "filled")
        b.clicked.connect(action[1])
        lay.addSpacing(8)
        lay.addWidget(b, 0, Qt.AlignmentFlag.AlignHCenter)
    lay.addStretch(3)
    return w

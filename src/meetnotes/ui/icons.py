"""Material Symbols (Rounded) icons, drawn from a small bundled font in the theme's colors.

The fonts in assets/ hold only the icons listed here; scripts/build_icon_font.py rebuilds them.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QIcon, QIconEngine, QPainter, QPixmap

ICONS = (
    # navigation
    "mic", "event_note", "task_alt", "search", "auto_awesome", "pending_actions", "settings",
    # recording / playback
    "fiber_manual_record", "stop", "stop_circle", "play_arrow", "pause", "replay_10", "forward_10", "speed",
    "graphic_eq", "volume_up", "headphones", "timer", "schedule",
    # actions
    "share", "content_copy", "mail", "description", "download", "upload_file", "folder_open", "delete",
    "refresh", "sync", "close", "check", "add", "edit", "send", "more_vert", "expand_more", "expand_less",
    "chevron_right",
    "open_in_new", "filter_list", "restart_alt", "cancel", "done_all", "question_answer", "notes",
    # status
    "warning", "error", "info", "check_circle", "person", "groups", "record_voice_over", "lightbulb",
    "dark_mode", "light_mode", "palette", "notifications", "hourglass_top",
    # meeting brief, empty states
    "lock", "help", "event", "flag", "arrow_forward", "play_circle", "forum", "checklist", "inbox",
    "summarize", "keyboard_arrow_right",
)

_ASSETS = Path(__file__).parent / "assets"
_families: dict[bool, str] = {}


def _family(filled: bool) -> str | None:
    if filled not in _families:
        path = _ASSETS / f"material-symbols-rounded-{'filled' if filled else 'outlined'}.ttf"
        fid = QFontDatabase.addApplicationFont(str(path))
        fams = QFontDatabase.applicationFontFamilies(fid) if fid >= 0 else []
        _families[filled] = fams[0] if fams else ""
    return _families[filled] or None


@lru_cache(maxsize=None)
def _codepoints() -> dict[str, int]:
    return json.loads((_ASSETS / "material-symbols.json").read_text(encoding="utf-8"))


def glyph(name: str) -> str:
    return chr(_codepoints()[name])


class _GlyphEngine(QIconEngine):
    """Draws the glyph at whatever size Qt asks for (crisp at any DPI), in a fixed color."""

    def __init__(self, name: str, color: QColor | str, filled: bool, disabled: QColor | None):
        super().__init__()
        self.name, self.color, self.filled, self.disabled = name, color, filled, disabled

    def _color(self) -> QColor:
        if isinstance(self.color, str) and not self.color.startswith("#"):
            from .theme import current  # a theme role: resolved at paint time, so theme switches apply

            return QColor(getattr(current(), self.color))
        return QColor(self.color)

    def paint(self, painter: QPainter, rect, mode, state) -> None:
        family = _family(self.filled)
        if not family:
            return
        f = QFont(family)
        f.setPixelSize(max(1, int(min(rect.width(), rect.height()))))
        f.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        painter.setFont(f)
        c = self._color()
        if mode == QIcon.Mode.Disabled:
            c = self.disabled or QColor(c.red(), c.green(), c.blue(), 97)  # M3: 38% opacity
        painter.setPen(c)
        painter.drawText(QRectF(rect), Qt.AlignmentFlag.AlignCenter, glyph(self.name))
        painter.restore()

    def pixmap(self, size: QSize, mode, state) -> QPixmap:
        pm = QPixmap(size)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        self.paint(p, pm.rect(), mode, state)
        p.end()
        return pm

    def clone(self) -> "_GlyphEngine":
        return _GlyphEngine(self.name, self.color, self.filled, self.disabled)


def icon(name: str, color: QColor | str | None = None, filled: bool = False) -> QIcon:
    """A Material Symbol as a QIcon. `color` is a theme role name (e.g. "primary", the default is
    "onSurfaceVariant") that follows theme changes, or a fixed QColor / "#rrggbb"."""
    if color is None:
        color = "onSurfaceVariant"
    elif not isinstance(color, str):
        color = QColor(color).name(QColor.NameFormat.HexArgb)
    return QIcon(_GlyphEngine(name, color, filled, None))

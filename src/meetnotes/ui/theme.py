"""Material Design 3 theme for the Qt widgets.

Colors are the official M3 color roles, generated from one seed color (your system accent
by default) with Google's color algorithm (materialyoucolor), in light or dark to match
the system. The stylesheet below maps them onto Qt widgets: M3 buttons, text fields, tabs,
lists, menus, checkboxes, sliders, progress bars and scrollbars. Widgets opt into variants
with dynamic properties, e.g. `button.setProperty("variant", "filled")` or
`label.setProperty("role", "muted")`; see `set_variant` / `set_role`.

Switching light/dark or the seed restyles everything at once; `notifier.changed` tells
views that render their own HTML to redraw.
"""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

from PySide6.QtCore import QObject, QStandardPaths, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontDatabase, QGuiApplication, QPalette, QPainter, QPixmap
from PySide6.QtWidgets import QApplication, QWidget

FALLBACK_SEED = "#6750A4"  # M3 baseline
ROLES = (
    "primary onPrimary primaryContainer onPrimaryContainer secondary onSecondary secondaryContainer "
    "onSecondaryContainer tertiary onTertiary tertiaryContainer onTertiaryContainer error onError errorContainer "
    "onErrorContainer surface onSurface surfaceVariant onSurfaceVariant surfaceContainerLowest surfaceContainerLow "
    "surfaceContainer surfaceContainerHigh surfaceContainerHighest surfaceDim surfaceBright outline outlineVariant "
    "inverseSurface inverseOnSurface inversePrimary scrim shadow"
).split()


def _snake(name: str) -> str:
    return re.sub(r"([A-Z])", r"_\1", name).lower()


@dataclass
class Theme:
    dark: bool
    seed: str
    colors: dict[str, str] = field(default_factory=dict)   # role (camelCase) -> "#rrggbb"

    def __getattr__(self, name: str) -> str:
        """theme.on_surface_variant / theme.onSurfaceVariant -> '#rrggbb'."""
        colors = self.__dict__.get("colors", {})
        if name in colors:
            return colors[name]
        camel = re.sub(r"_([a-z])", lambda m: m.group(1).upper(), name)
        if camel in colors:
            return colors[camel]
        raise AttributeError(name)

    def q(self, name: str) -> QColor:
        return QColor(getattr(self, name))

    # ---------------------------------------------------------------- derived colors
    def layer(self, base: str, on: str, opacity: float) -> str:
        """M3 state layer: `on` color at `opacity` over `base` (hover .08, focus/pressed .10)."""
        b, o = QColor(getattr(self, base) if not base.startswith("#") else base), QColor(
            getattr(self, on) if not on.startswith("#") else on)
        mix = lambda x, y: round(x + (y - x) * opacity)  # noqa: E731
        return QColor(mix(b.red(), o.red()), mix(b.green(), o.green()), mix(b.blue(), o.blue())).name()

    def alpha(self, name: str, a: float) -> str:
        c = self.q(name)
        return f"rgba({c.red()}, {c.green()}, {c.blue()}, {a:.2f})"

    def custom(self, hue: float, chroma: float = 48.0) -> str:
        """A color with the given hue, at the theme's tone and harmonized toward the seed
        (for speaker colors and status dots, so they sit well with the palette)."""
        from materialyoucolor.blend import Blend
        from materialyoucolor.hct import Hct

        base = Hct.from_hct(hue, chroma, 80 if self.dark else 40).to_int()
        harmonized = Blend.harmonize(base, QColor(self.seed).rgb() & 0xFFFFFFFF | 0xFF000000)
        return QColor.fromRgb(harmonized & 0xFFFFFF).name()

    def status_color(self, status: str) -> str:
        if status in ("error", "failed", "recording"):
            return self.error
        if status in ("ready", "done"):
            return self.custom(142, 40)
        if status in ("transcribing", "summarizing", "running"):
            return self.custom(70, 56)
        if status in ("recorded", "transcribed"):
            return self.primary
        return self.outline


def build_theme(seed: str, dark: bool) -> Theme:
    from materialyoucolor.dynamiccolor.material_dynamic_colors import MaterialDynamicColors as M
    from materialyoucolor.hct import Hct
    from materialyoucolor.scheme.scheme_tonal_spot import SchemeTonalSpot

    argb = QColor(seed).rgb() & 0xFFFFFFFF | 0xFF000000
    scheme = SchemeTonalSpot(Hct.from_int(argb), dark, 0.0, spec_version="2021")
    colors = {}
    for role in ROLES:
        v = getattr(M, role).get_argb(scheme) if hasattr(getattr(M, role), "get_argb") else \
            getattr(M, role).get_hct(scheme).to_int()
        colors[role] = QColor.fromRgb(v & 0xFFFFFF).name()
    return Theme(dark, QColor(seed).name(), colors)


# ---------------------------------------------------------------- system state
def system_accent() -> str | None:
    """The OS accent color: Windows' DWM accent, macOS' accent via Qt; None if unknown."""
    if sys.platform == "win32":
        try:
            import winreg

            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\DWM") as k:
                abgr = winreg.QueryValueEx(k, "AccentColor")[0]
            return QColor(abgr & 0xFF, (abgr >> 8) & 0xFF, (abgr >> 16) & 0xFF).name()
        except OSError:
            return None
    accent = _SYSTEM_PALETTE.get("accent")
    return accent


def system_is_dark() -> bool:
    hints = QGuiApplication.styleHints()
    scheme = hints.colorScheme()
    if scheme == Qt.ColorScheme.Dark:
        return True
    if scheme == Qt.ColorScheme.Light:
        return False
    return QGuiApplication.palette().window().color().lightness() < 128


_SYSTEM_PALETTE: dict[str, str] = {}
_current: Theme | None = None


class _Notifier(QObject):
    changed = Signal(object)  # Theme


notifier = _Notifier()  # exists before apply(), so widgets can always connect
_hooked = False


def current() -> Theme:
    global _current
    if _current is None:  # used before apply() (e.g. tests): a sensible default
        _current = build_theme(FALLBACK_SEED, False)
    return _current


# ---------------------------------------------------------------- fonts
def _ui_font() -> QFont:
    families = set(QFontDatabase.families())
    for name in ("Roboto Flex", "Roboto", "Segoe UI Variable Text", "Segoe UI", ".AppleSystemUIFont",
                 "Helvetica Neue"):
        if name in families or name.startswith("."):
            if name.startswith(".") and sys.platform != "darwin":
                continue
            f = QFont(name)
            break
    else:
        f = QApplication.font()
    f.setPixelSize(14)  # M3 body-medium
    f.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    return f


# ---------------------------------------------------------------- apply
def apply(app: QApplication, mode: str = "system", seed: str = "system") -> Theme:
    """mode: system | light | dark. seed: 'system' (OS accent) or '#rrggbb'."""
    global _current, _hooked
    if not _hooked:
        _hooked = True
        _SYSTEM_PALETTE["accent"] = QGuiApplication.palette().color(QPalette.ColorRole.Accent).name()
        QGuiApplication.styleHints().colorSchemeChanged.connect(lambda _s: _reapply(app))
    app.setProperty("m3_mode", mode)
    app.setProperty("m3_seed", seed)

    dark = system_is_dark() if mode == "system" else mode == "dark"
    if mode != "system":  # title bars and native dialogs follow the forced scheme (Qt 6.8+)
        QGuiApplication.styleHints().setColorScheme(Qt.ColorScheme.Dark if dark else Qt.ColorScheme.Light)
    else:
        QGuiApplication.styleHints().unsetColorScheme()
    color = seed if seed and seed != "system" and QColor(seed).isValid() else (system_accent() or FALLBACK_SEED)
    t = build_theme(color, dark)
    _current = t

    app.setStyle("Fusion")
    app.setFont(_ui_font())
    app.setPalette(_palette(t))
    app.setStyleSheet(stylesheet(t))
    notifier.changed.emit(t)
    return t


def _reapply(app: QApplication) -> None:
    if app.property("m3_mode") == "system":
        apply(app, "system", app.property("m3_seed") or "system")


def _palette(t: Theme) -> QPalette:
    p = QPalette()
    R = QPalette.ColorRole
    pairs = {
        R.Window: t.surfaceContainer, R.WindowText: t.onSurface, R.Base: t.surface,
        R.AlternateBase: t.surfaceContainerLow, R.Text: t.onSurface, R.Button: t.surfaceContainerHigh,
        R.ButtonText: t.onSurface, R.Highlight: t.secondaryContainer, R.HighlightedText: t.onSecondaryContainer,
        R.ToolTipBase: t.inverseSurface, R.ToolTipText: t.inverseOnSurface, R.PlaceholderText: t.onSurfaceVariant,
        R.Link: t.primary, R.LinkVisited: t.tertiary, R.Accent: t.primary, R.BrightText: t.error,
        R.Light: t.surfaceBright, R.Midlight: t.surfaceContainerHigh, R.Mid: t.outlineVariant,
        R.Dark: t.outline, R.Shadow: t.shadow,
    }
    for role, color in pairs.items():
        p.setColor(role, QColor(color))
    dim = QColor(t.onSurface)
    dim.setAlphaF(0.38)
    for role in (R.Text, R.WindowText, R.ButtonText):
        p.setColor(QPalette.ColorGroup.Disabled, role, dim)
    return p


# ---------------------------------------------------------------- QSS images
def _cache_dir() -> Path:
    d = Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.CacheLocation) or ".") / "theme"
    d.mkdir(parents=True, exist_ok=True)
    return d


def glyph_png(name: str, color: str, px: int = 18, filled: bool = False) -> str:
    """A Material Symbol rendered to a PNG (stylesheets need files for indicator images)."""
    from .icons import icon

    path = _cache_dir() / f"{name}-{color.strip('#')}-{px}{'-f' if filled else ''}.png"
    if not path.exists():
        pm = icon(name, color, filled).pixmap(px * 2, px * 2)  # 2x for high-DPI screens
        pm.setDevicePixelRatio(2.0)
        pm.save(str(path))
    return path.as_posix()


def _dot_png(color: str, px: int = 10) -> str:
    path = _cache_dir() / f"dot-{color.strip('#')}-{px}.png"
    if not path.exists():
        pm = QPixmap(px * 2, px * 2)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setBrush(QColor(color))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(0, 0, px * 2, px * 2)
        p.end()
        pm.save(str(path))
    return path.as_posix()


# ---------------------------------------------------------------- helpers for widgets
def set_variant(w: QWidget, variant: str) -> QWidget:
    """Buttons: filled | tonal | outlined | text | danger | icon | fab | fab-danger. Fields: search."""
    w.setProperty("variant", variant)
    _repolish(w)
    return w


def menu_button(w: QWidget, menu) -> QWidget:
    """A tool button that opens `menu` on click, with the M3 dropdown arrow."""
    from PySide6.QtWidgets import QToolButton

    w.setMenu(menu)
    w.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
    w.setProperty("menu", True)
    _repolish(w)
    return w


def chip(text: str, checked: bool = False):
    """M3 filter chip: a checkable button that shows a check mark when selected."""
    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import QToolButton

    from .icons import icon

    b = QToolButton(text=text)
    b.setCheckable(True)
    b.setChecked(checked)
    b.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
    set_variant(b, "chip")

    def sync(_=None) -> None:
        b.setIcon(icon("check", "onSecondaryContainer") if b.isChecked() else QIcon())

    b.toggled.connect(sync)
    sync()
    return b


def set_role(w: QWidget, role: str) -> QWidget:
    """Labels: muted | warning | headline | title | label."""
    w.setProperty("role", role)
    _repolish(w)
    return w


def _repolish(w: QWidget) -> None:
    st = w.style()
    st.unpolish(w)
    st.polish(w)


# ---------------------------------------------------------------- stylesheet
_QSS = """
* {{ outline: none; }}
QWidget {{ color: {onSurface}; selection-background-color: {selection}; selection-color: {onSurface}; }}
QMainWindow, QDialog, QMessageBox {{ background: {surfaceContainer}; }}
QDialog QTabWidget::pane {{ background: {surface}; }}
QWidget#contentPane {{ background: {surface}; border-radius: 16px; }}
QStackedWidget, QStackedWidget > QWidget {{ background: transparent; }}
QToolTip {{ background: {inverseSurface}; color: {inverseOnSurface}; border: none; border-radius: 4px;
            padding: 4px 8px; }}

/* ---------- text roles ---------- */
QLabel[role="muted"] {{ color: {onSurfaceVariant}; }}
QLabel[role="warning"] {{ color: {error}; }}
QLabel[role="headline"] {{ font-size: 24px; color: {onSurface}; }}
QLabel[role="title"] {{ font-size: 16px; font-weight: 600; color: {onSurface}; }}
QLabel[role="label"] {{ font-size: 12px; font-weight: 600; color: {onSurfaceVariant}; }}
QLabel[role="display"] {{ font-size: 45px; color: {onSurface}; }}
QLabel[role="body"] {{ font-size: 15px; color: {onSurface}; }}
QLabel[role="lead"] {{ font-size: 17px; color: {onPrimaryContainer}; }}
QLabel[role="overline"] {{ font-size: 12px; font-weight: 700; color: {onPrimaryContainer}; letter-spacing: 0.6px; }}
QLabel[role="title-large"] {{ font-size: 22px; color: {onSurface}; }}
QLabel[role="body"] a, QLabel a {{ color: {primary}; }}

/* chips (M3 assist/suggestion chips as labels) */
QLabel[chip="neutral"] {{ background: {surfaceContainerHighest}; color: {onSurfaceVariant}; border-radius: 8px;
                          padding: 3px 10px; font-size: 12px; font-weight: 600; }}
QLabel[chip="error"] {{ background: {errorContainer}; color: {onErrorContainer}; border-radius: 8px;
                        padding: 3px 10px; font-size: 12px; font-weight: 600; }}
QLabel[chip="count"] {{ background: {primary}; color: {onPrimary}; border-radius: 10px;
                        padding: 1px 8px; font-size: 12px; font-weight: 700; }}
QLabel[chip="meta"] {{ background: transparent; color: {onSurfaceVariant}; border: 1px solid {outlineVariant};
                       border-radius: 8px; padding: 3px 10px; font-size: 12px; font-weight: 600; }}
QLabel[chip="private"] {{ background: {tertiaryContainer}; color: {onTertiaryContainer}; border-radius: 8px;
                          padding: 3px 10px; font-size: 12px; font-weight: 600; }}
QLabel[iconBadge="secondary"] {{ background: {secondaryContainer}; border-radius: 18px; }}
QLabel[iconBadge="tertiary"] {{ background: {tertiaryContainer}; border-radius: 18px; }}
QLabel[iconBadge="error"] {{ background: {errorContainer}; border-radius: 18px; }}
QLabel[iconBadge="primary"] {{ background: {primaryContainer}; border-radius: 18px; }}
QLabel[iconBadge="empty"] {{ background: {surfaceContainerHigh}; border-radius: 40px; }}
QWidget#briefBody {{ background: transparent; }}
QScrollArea {{ background: transparent; border: none; }}
QScrollArea > QWidget > QWidget {{ background: transparent; }}
QLabel {{ background: transparent; }}

/* ---------- buttons (common buttons: tonal by default, filled for the main action) ---------- */
QPushButton {{ background: {secondaryContainer}; color: {onSecondaryContainer}; border: none;
               border-radius: 20px; min-height: 40px; padding: 0 24px; font-weight: 600; }}
QPushButton:hover {{ background: {tonal_hover}; }}
QPushButton:pressed {{ background: {tonal_press}; }}
QPushButton:default, QPushButton[variant="filled"] {{ background: {primary}; color: {onPrimary}; }}
QPushButton:default:hover, QPushButton[variant="filled"]:hover {{ background: {primary_hover}; }}
QPushButton:default:pressed, QPushButton[variant="filled"]:pressed {{ background: {primary_press}; }}
QPushButton[variant="outlined"] {{ background: transparent; color: {primary}; border: 1px solid {outline}; }}
QPushButton[variant="outlined"]:hover {{ background: {text_hover}; }}
QPushButton[variant="text"] {{ background: transparent; color: {primary}; padding: 0 12px; }}
QPushButton[variant="text"]:hover {{ background: {text_hover}; }}
QPushButton[variant="text"]:pressed {{ background: {text_press}; }}
QPushButton[variant="danger"] {{ background: {error}; color: {onError}; }}
QPushButton[variant="danger"]:hover {{ background: {error_hover}; }}
QPushButton[variant="fab"], QPushButton[variant="fab-danger"] {{ min-height: 56px; border-radius: 16px;
               padding: 0 24px 0 18px; font-size: 16px; }}
QPushButton[variant="fab"] {{ background: {primaryContainer}; color: {onPrimaryContainer}; }}
QPushButton[variant="fab"]:hover {{ background: {L_fab}; }}
QPushButton[variant="fab-danger"] {{ background: {error}; color: {onError}; }}
QPushButton[variant="fab-danger"]:hover {{ background: {error_hover}; }}
QPushButton:disabled {{ background: {disabled_bg}; color: {disabled_fg}; border-color: {disabled_bg}; }}
QPushButton[variant="text"]:disabled {{ background: transparent; }}
QPushButton::menu-indicator {{ image: url({arrow_primary}); subcontrol-position: right center;
                               subcontrol-origin: padding; right: 10px; width: 18px; height: 18px; }}

/* tool buttons: text buttons in toolbars, round icon buttons */
QToolButton {{ background: transparent; color: {primary}; border: none; border-radius: 20px;
               min-height: 40px; padding: 0 12px; font-weight: 600; }}
QToolButton:hover {{ background: {text_hover}; }}
QToolButton:pressed {{ background: {text_press}; }}
QToolButton:checked {{ background: {secondaryContainer}; color: {onSecondaryContainer}; }}
QToolButton:disabled {{ color: {disabled_fg}; background: transparent; }}
QToolButton[menu="true"] {{ padding-right: 30px; }}
QToolButton::menu-indicator {{ image: url({arrow_primary}); subcontrol-position: right center;
                               subcontrol-origin: padding; right: 8px; width: 18px; height: 18px; }}
/* icons inside text fields (leading search icon, clear button): no button chrome */
QLineEdit QToolButton {{ min-height: 0; min-width: 0; padding: 0; border-radius: 0; background: transparent; }}
QToolButton[variant="icon"] {{ min-width: 40px; max-width: 40px; min-height: 40px; max-height: 40px;
                               padding: 0; color: {onSurfaceVariant}; }}
QToolButton[variant="icon"]:hover {{ background: {icon_hover}; }}
QToolButton[variant="icon"]:pressed {{ background: {icon_press}; }}
QToolButton[variant="tonal"] {{ background: {secondaryContainer}; color: {onSecondaryContainer};
                                padding: 0 16px; }}
QToolButton[variant="tonal"]:hover {{ background: {tonal_hover}; }}
QToolButton[variant="filled-icon"] {{ background: {primary}; min-width: 40px; max-width: 40px;
                                      min-height: 40px; max-height: 40px; padding: 0; }}
QToolButton[variant="filled-icon"]:hover {{ background: {primary_hover}; }}

QToolButton[variant="chip-link"] {{ background: transparent; color: {primary}; border: 1px solid {outlineVariant};
                                    border-radius: 8px; min-height: 24px; max-height: 26px; padding: 0 8px 0 4px;
                                    font-size: 12px; font-weight: 600; }}
QToolButton[variant="chip-link"]:hover {{ background: {text_hover}; }}

/* filter chips */
QToolButton[variant="chip"] {{ background: transparent; color: {onSurfaceVariant}; border: 1px solid {outline};
                               border-radius: 8px; min-height: 30px; max-height: 32px; padding: 0 12px;
                               font-weight: 600; }}
QToolButton[variant="chip"]:hover {{ background: {item_hover}; }}
QToolButton[variant="chip"]:checked {{ background: {secondaryContainer}; color: {onSecondaryContainer};
                                       border-color: {secondaryContainer}; padding-left: 8px; }}
QToolButton[variant="chip"]:checked:hover {{ background: {tonal_hover}; }}

/* ---------- text fields (outlined) ---------- */
QLineEdit, QPlainTextEdit, QTextEdit, QSpinBox, QDoubleSpinBox, QComboBox, QKeySequenceEdit QLineEdit {{
    background: transparent; color: {onSurface}; border: 1px solid {outline}; border-radius: 8px; }}
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox {{ min-height: 38px; padding: 0 12px; }}
QPlainTextEdit, QTextEdit {{ padding: 8px; }}
QLineEdit:hover, QPlainTextEdit:hover, QTextEdit:hover, QSpinBox:hover, QDoubleSpinBox:hover,
QComboBox:hover {{ border-color: {onSurface}; }}
QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus,
QComboBox:focus, QComboBox:on {{ border: 2px solid {primary}; }}
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus {{ padding: 0 11px; }}
QPlainTextEdit:focus, QTextEdit:focus {{ padding: 7px; }}
QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled, QPlainTextEdit:disabled {{
    color: {disabled_fg}; border-color: {disabled_bg}; }}
QLineEdit:read-only {{ background: {surfaceContainerLow}; }}
QLineEdit[variant="search"] {{ background: {surfaceContainerHigh}; border: none; border-radius: 24px;
                                min-height: 48px; padding: 0 16px; font-size: 15px; }}
QLineEdit[variant="search"]:hover {{ background: {search_hover}; }}
QLineEdit[variant="search"]:focus {{ border: none; padding: 0 16px; background: {surfaceContainerHighest}; }}
QLineEdit[variant="title"] {{ background: transparent; border: 1px solid transparent; border-radius: 8px;
                               font-size: 24px; padding: 0 6px; min-height: 40px; }}
QLineEdit[variant="title"]:hover {{ border-color: {outlineVariant}; }}
QLineEdit[variant="title"]:focus {{ border: 2px solid {primary}; padding: 0 5px; }}
QTextBrowser, QTextEdit[readOnly="true"] {{ border: none; background: transparent; padding: 0; }}

QSpinBox::up-button, QSpinBox::down-button, QDoubleSpinBox::up-button, QDoubleSpinBox::down-button {{
    border: none; background: transparent; width: 20px; }}
QSpinBox {{ padding-right: 24px; }}
QSpinBox::up-button, QDoubleSpinBox::up-button {{ subcontrol-position: top right; margin: 4px 4px 0 0; }}
QSpinBox::down-button, QDoubleSpinBox::down-button {{ subcontrol-position: bottom right; margin: 0 4px 4px 0; }}
QSpinBox::up-button:hover, QSpinBox::down-button:hover {{ background: {item_hover}; border-radius: 4px; }}
QSpinBox::up-arrow, QDoubleSpinBox::up-arrow {{ image: url({arrow_up}); width: 16px; height: 16px; }}
QSpinBox::down-arrow, QDoubleSpinBox::down-arrow {{ image: url({arrow}); width: 16px; height: 16px; }}
QSpinBox::up-arrow:disabled, QSpinBox::down-arrow:disabled {{ image: none; }}

QComboBox {{ padding-right: 32px; }}
QComboBox::drop-down {{ border: none; width: 32px; subcontrol-origin: padding; subcontrol-position: right center; }}
QComboBox::down-arrow {{ image: url({arrow}); width: 18px; height: 18px; }}
QComboBox QAbstractItemView {{ background: {surfaceContainer}; color: {onSurface}; border: 1px solid {outlineVariant};
    border-radius: 4px; padding: 4px 0; selection-background-color: {secondaryContainer};
    selection-color: {onSecondaryContainer}; outline: none; }}
QComboBox QAbstractItemView::item {{ min-height: 36px; padding: 0 12px; }}

/* ---------- menus ---------- */
QMenu {{ background: {surfaceContainer}; color: {onSurface}; border: 1px solid {outlineVariant};
         border-radius: 4px; padding: 6px 0; }}
QMenu::item {{ padding: 9px 28px 9px 14px; background: transparent; }}
QMenu::item:selected {{ background: {item_hover}; }}
QMenu::item:disabled {{ color: {disabled_fg}; }}
QMenu::separator {{ height: 1px; background: {outlineVariant}; margin: 6px 0; }}
QMenu::icon {{ padding-left: 12px; }}
QMenu::right-arrow {{ image: url({arrow}); }}

/* ---------- tabs (primary tabs) ---------- */
QTabWidget::pane {{ border: none; border-top: 1px solid {outlineVariant}; top: -1px; }}
QTabBar {{ qproperty-drawBase: 0; background: transparent; }}
QTabBar::tab {{ background: transparent; color: {onSurfaceVariant}; padding: 12px 18px; min-width: 56px;
                border: none; border-bottom: 3px solid transparent; font-weight: 600; }}
QTabBar::tab:hover {{ background: {item_hover}; color: {onSurface}; border-top-left-radius: 8px;
                      border-top-right-radius: 8px; }}
QTabBar::tab:selected {{ color: {primary}; border-bottom: 3px solid {primary}; }}

/* ---------- lists, trees, tables ---------- */
QListView, QTreeView, QTableView, QListWidget, QTreeWidget, QTableWidget {{ background: transparent;
    border: none; alternate-background-color: {surfaceContainerLow}; gridline-color: {outlineVariant}; }}
QListView::item, QTreeView::item {{ padding: 6px 4px; border: none; }}
QTreeView[comfortable="true"]::item {{ padding: 12px 6px; }}
QListView::item:hover, QTreeView::item:hover, QTableView::item:hover {{ background: {item_hover}; }}
QListView::item:selected, QTreeView::item:selected, QTableView::item:selected {{
    background: {secondaryContainer}; color: {onSecondaryContainer}; }}
QTreeView::branch {{ background: transparent; }}
QTreeView::branch:selected {{ background: {secondaryContainer}; }}
QHeaderView {{ background: transparent; border: none; }}
QHeaderView::section {{ background: transparent; color: {onSurfaceVariant}; border: none;
    border-bottom: 1px solid {outlineVariant}; padding: 8px 6px; font-weight: 600; font-size: 12px; }}
QTableCornerButton::section {{ background: transparent; border: none; }}

/* ---------- checkboxes and radio buttons ---------- */
QCheckBox, QRadioButton {{ spacing: 12px; background: transparent; min-height: 32px; }}
QCheckBox::indicator, QTreeView::indicator, QListView::indicator, QTableView::indicator {{
    width: 14px; height: 14px; border: 2px solid {onSurfaceVariant}; border-radius: 3px; background: transparent; }}
QCheckBox::indicator:hover, QTreeView::indicator:hover {{ border-color: {onSurface}; }}
QCheckBox::indicator:checked, QTreeView::indicator:checked, QListView::indicator:checked,
QTableView::indicator:checked {{ background: {primary}; border-color: {primary}; image: url({check}); }}
QCheckBox::indicator:disabled {{ border-color: {disabled_fg}; }}
QRadioButton::indicator {{ width: 16px; height: 16px; border: 2px solid {onSurfaceVariant}; border-radius: 10px; }}
QRadioButton::indicator:checked {{ border-color: {primary}; image: url({radio}); }}

/* ---------- progress, sliders, scrollbars ---------- */
QProgressBar {{ background: {secondaryContainer}; border: none; border-radius: 2px; max-height: 4px;
                min-height: 4px; text-align: center; color: transparent; }}
QProgressBar::chunk {{ background: {primary}; border-radius: 2px; }}
QSlider::groove:horizontal {{ height: 4px; background: {secondaryContainer}; border-radius: 2px; }}
QSlider::sub-page:horizontal {{ background: {primary}; border-radius: 2px; }}
QSlider::handle:horizontal {{ background: {primary}; width: 16px; height: 16px; margin: -6px 0; border-radius: 8px; }}
QSlider::handle:horizontal:hover {{ background: {primary_hover}; }}
QScrollBar:vertical {{ background: transparent; width: 12px; margin: 2px; }}
QScrollBar:horizontal {{ background: transparent; height: 12px; margin: 2px; }}
QScrollBar::handle {{ background: {scroll}; border-radius: 4px; min-height: 32px; min-width: 32px; margin: 2px; }}
QScrollBar::handle:hover {{ background: {scroll_hover}; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; border: none; background: none; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: none; }}

/* ---------- containers ---------- */
QFrame[card="hero"] {{ background: {primaryContainer}; border: none; border-radius: 28px; }}
QFrame[card="hero"] QLabel {{ background: transparent; color: {onPrimaryContainer}; }}
QFrame[card="rec"] {{ background: {errorContainer}; border: none; border-radius: 28px; }}
QFrame[card="rec"] QLabel {{ background: transparent; color: {onErrorContainer}; }}
QFrame[card="player"] {{ background: {surfaceContainerLow}; border: none; border-radius: 24px; }}
QFrame[card="filled"] {{ background: {surfaceContainerHighest}; border: none; border-radius: 12px; }}
QFrame[card="low"] {{ background: {surfaceContainerLow}; border: none; border-radius: 12px; }}
QFrame[card="outlined"] {{ background: {surface}; border: 1px solid {outlineVariant}; border-radius: 12px; }}
QFrame[banner="info"] {{ background: {secondaryContainer}; border: none; border-radius: 12px; }}
QFrame[banner="info"] QLabel {{ color: {onSecondaryContainer}; }}
QFrame[banner="error"] {{ background: {errorContainer}; border: none; border-radius: 12px; }}
QFrame[banner="error"] QLabel {{ color: {onErrorContainer}; }}
QFrame[banner="recording"] {{ background: {errorContainer}; border: none; border-radius: 12px; }}
QFrame[banner="recording"] QLabel {{ color: {onErrorContainer}; }}
QFrame#toast {{ background: {surfaceContainerHigh}; border: 1px solid {outlineVariant}; border-radius: 16px; }}
QFrame[divider="true"] {{ background: {outlineVariant}; border: none; max-height: 1px; min-height: 1px; }}
QSplitter::handle {{ background: transparent; width: 10px; height: 10px; }}
QStatusBar {{ background: {surfaceContainer}; color: {onSurfaceVariant}; border: none; }}
QStatusBar::item {{ border: none; }}
QStatusBar QLabel {{ color: {onSurfaceVariant}; }}
QGroupBox {{ border: 1px solid {outlineVariant}; border-radius: 12px; margin-top: 18px; padding: 12px; }}
QGroupBox::title {{ subcontrol-origin: margin; left: 12px; padding: 0 4px; color: {onSurfaceVariant}; }}
QDialogButtonBox QPushButton {{ min-width: 72px; }}
"""


def stylesheet(t: Theme) -> str:
    L = t.layer
    v = dict(t.colors)
    v.update(
        disabled_bg=t.alpha("onSurface", 0.12), disabled_fg=t.alpha("onSurface", 0.38),
        check=glyph_png("check", t.onPrimary, 16), arrow=glyph_png("expand_more", t.onSurfaceVariant, 18), arrow_up=glyph_png("expand_less", t.onSurfaceVariant, 18),
        arrow_primary=glyph_png("expand_more", t.primary, 18), radio=_dot_png(t.primary, 5),
        primary_hover=L("primary", "onPrimary", 0.08), primary_press=L("primary", "onPrimary", 0.10),
        tonal_hover=L("secondaryContainer", "onSecondaryContainer", 0.08),
        tonal_press=L("secondaryContainer", "onSecondaryContainer", 0.10),
        text_hover=t.alpha("primary", 0.08), text_press=t.alpha("primary", 0.10),
        error_hover=L("error", "onError", 0.08), L_fab=L("primaryContainer", "onPrimaryContainer", 0.08),
        icon_hover=t.alpha("onSurfaceVariant", 0.08), icon_press=t.alpha("onSurfaceVariant", 0.10),
        item_hover=t.alpha("onSurface", 0.08), selection=t.alpha("primary", 0.30),
        scroll=t.alpha("onSurfaceVariant", 0.35), scroll_hover=t.alpha("onSurfaceVariant", 0.6),
        search_hover=L("surfaceContainerHigh", "onSurface", 0.08),
    )
    return _QSS.format(**v)

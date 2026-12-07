"""Small always-on-top prompts near the tray: "Record this meeting?" and "Stop recording?"."""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout, QWidget

from . import theme
from .common import app_icon
from .icons import icon


class _Toast(QWidget):
    """Frameless panel in the bottom-right corner (top-right on macOS, under the menu bar)."""

    def __init__(self, timeout_s: int):
        super().__init__(None, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.WindowStaysOnTopHint)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)  # rounded corners
        self.remaining = timeout_s
        frame = QFrame(self)
        frame.setObjectName("toast")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(frame)
        self.body = QVBoxLayout(frame)
        self.body.setContentsMargins(20, 16, 16, 16)
        self.body.setSpacing(10)
        head = QHBoxLayout()
        logo = QLabel()
        logo.setPixmap(app_icon().pixmap(22, 22))
        head.addWidget(logo)
        self.title = QLabel()
        theme.set_role(self.title, "title")
        head.addWidget(self.title, 1)
        from PySide6.QtWidgets import QToolButton

        close = QToolButton()
        close.setIcon(icon("close"))
        close.setToolTip("Close")
        theme.set_variant(close, "icon")
        close.clicked.connect(self.dismiss)
        head.addWidget(close)
        self.body.addLayout(head)
        self.text = QLabel()
        self.text.setWordWrap(True)
        self.body.addWidget(self.text)
        theme.set_role(self.text, "muted")
        self.buttons = QHBoxLayout()
        self.buttons.setSpacing(8)
        self.buttons.addStretch(1)
        self.setFixedWidth(380)
        self._timer = QTimer(self, interval=1000)
        self._timer.timeout.connect(self._tick)

    def popup(self) -> None:
        self.body.addLayout(self.buttons)
        self.on_tick()  # fill in the text first, so the size fits it
        self.adjustSize()
        screen = QGuiApplication.primaryScreen().availableGeometry()
        import sys

        y = screen.top() + 12 if sys.platform == "darwin" else screen.bottom() - self.height() - 12
        self.move(screen.right() - self.width() - 12, y)
        self.show()
        self.raise_()
        self._timer.start()
        self._tick(first=True)

    def _tick(self, first: bool = False) -> None:
        if not first:
            self.remaining -= 1
        self.on_tick()
        if self.remaining <= 0:
            self._timer.stop()
            self.on_timeout()

    def on_tick(self) -> None: ...

    def on_timeout(self) -> None:
        self.dismiss()

    def dismiss(self) -> None:
        self._timer.stop()
        self.close()


class RecordPrompt(_Toast):
    """'<App> is using your microphone. Record this meeting?'"""

    record = Signal(str)   # title (may be empty)
    dismissed = Signal()

    def __init__(self, app_name: str, timeout_s: int = 60):
        super().__init__(timeout_s)
        self.title.setText("Record this meeting?")
        self.text.setText(f"{app_name} started using your microphone."
                          if app_name != "a call" else "A call seems to have started.")
        self.title_edit = QLineEdit(placeholderText="Meeting title (optional)")
        self.body.addWidget(self.title_edit)
        later = QPushButton("Not now")
        theme.set_variant(later, "text")
        later.clicked.connect(self.dismiss)
        rec = QPushButton("Record")
        rec.setDefault(True)
        theme.set_variant(rec, "danger")
        rec.setIcon(icon("fiber_manual_record", "onError", filled=True))
        rec.clicked.connect(self._record)
        self.title_edit.returnPressed.connect(self._record)
        self.buttons.addWidget(later)
        self.buttons.addWidget(rec)
        self._acted = False

    def _record(self) -> None:
        self._acted = True
        self.record.emit(self.title_edit.text().strip())
        self.dismiss()

    def closeEvent(self, e) -> None:
        if not self._acted:
            self._acted = True
            self.dismissed.emit()
        super().closeEvent(e)


class StopPrompt(_Toast):
    """'The call ended. Stopping in 30 s' with Stop now / Keep recording."""

    stop = Signal()
    keep = Signal()

    def __init__(self, app_name: str, timeout_s: int = 30):
        super().__init__(timeout_s)
        self.app_name = app_name
        self.title.setText("Meeting ended?")
        keep = QPushButton("Keep recording")
        theme.set_variant(keep, "text")
        keep.clicked.connect(self._keep)
        stop = QPushButton("Stop now")
        stop.setDefault(True)
        theme.set_variant(stop, "filled")
        stop.setIcon(icon("stop", "onPrimary", filled=True))
        stop.clicked.connect(self._stop)
        self.buttons.addWidget(keep)
        self.buttons.addWidget(stop)
        self._acted = False

    def on_tick(self) -> None:
        self.text.setText(f"{self.app_name} stopped using your microphone. "
                          f"The recording stops in {self.remaining} s.")

    def on_timeout(self) -> None:
        self._stop()

    def _stop(self) -> None:
        if not self._acted:
            self._acted = True
            self.stop.emit()
        self.dismiss()

    def _keep(self) -> None:
        if not self._acted:
            self._acted = True
            self.keep.emit()
        self.dismiss()

    def closeEvent(self, e) -> None:
        if not self._acted:  # closed with ✕: treat as "keep recording", never lose audio silently
            self._acted = True
            self.keep.emit()
        super().closeEvent(e)

"""System-wide hotkey (Windows: RegisterHotKey). Elsewhere it falls back to an in-app shortcut."""

from __future__ import annotations

import sys

from PySide6.QtCore import QAbstractNativeEventFilter, QObject, Qt, Signal
from PySide6.QtGui import QKeySequence

WM_HOTKEY = 0x0312
MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_WIN, MOD_NOREPEAT = 0x1, 0x2, 0x4, 0x8, 0x4000
_HOTKEY_ID = 0xB0B


def _to_win(seq: str) -> tuple[int, int] | None:
    """'Ctrl+Alt+R' -> (modifiers, virtual-key code)."""
    ks = QKeySequence(seq)
    if ks.isEmpty():
        return None
    combo = ks[0]
    key = combo.key()
    mods = combo.keyboardModifiers()
    m = MOD_NOREPEAT
    if mods & Qt.KeyboardModifier.ControlModifier:
        m |= MOD_CONTROL
    if mods & Qt.KeyboardModifier.AltModifier:
        m |= MOD_ALT
    if mods & Qt.KeyboardModifier.ShiftModifier:
        m |= MOD_SHIFT
    if mods & Qt.KeyboardModifier.MetaModifier:
        m |= MOD_WIN
    k = int(key.value) if hasattr(key, "value") else int(key)
    if Qt.Key.Key_A.value <= k <= Qt.Key.Key_Z.value or Qt.Key.Key_0.value <= k <= Qt.Key.Key_9.value:
        vk = k  # ASCII == VK for letters and digits
    elif Qt.Key.Key_F1.value <= k <= Qt.Key.Key_F24.value:
        vk = 0x70 + (k - Qt.Key.Key_F1.value)
    else:
        return None
    return m, vk


class GlobalHotkey(QObject, QAbstractNativeEventFilter):
    activated = Signal()

    def __init__(self, parent: QObject | None = None):
        QObject.__init__(self, parent)
        QAbstractNativeEventFilter.__init__(self)
        self._registered = False
        self._installed = False
        self.error: str | None = None

    def set(self, seq: str) -> bool:
        """(Re)register the hotkey. Returns False if it's unsupported or taken by another app."""
        self.clear()
        self.error = None
        if not seq or sys.platform != "win32":
            return False
        parsed = _to_win(seq)
        if parsed is None:
            self.error = f"{seq} can't be used as a global hotkey; use letters, digits or F-keys."
            return False
        import ctypes

        from PySide6.QtCore import QCoreApplication

        if not self._installed:
            QCoreApplication.instance().installNativeEventFilter(self)
            self._installed = True
        # hWnd=None: WM_HOTKEY is posted to this (the GUI) thread's message queue
        if not ctypes.windll.user32.RegisterHotKey(None, _HOTKEY_ID, parsed[0], parsed[1]):
            self.error = f"{seq} is already used by another app."
            return False
        self._registered = True
        return True

    def clear(self) -> None:
        if self._registered and sys.platform == "win32":
            import ctypes

            ctypes.windll.user32.UnregisterHotKey(None, _HOTKEY_ID)
        self._registered = False

    def nativeEventFilter(self, event_type, message):
        if self._registered and event_type == b"windows_generic_MSG":
            import ctypes.wintypes

            msg = ctypes.wintypes.MSG.from_address(int(message))
            if msg.message == WM_HOTKEY and msg.wParam == _HOTKEY_ID:
                self.activated.emit()
                return True, 0
        return False, 0

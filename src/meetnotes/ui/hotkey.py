"""System-wide hotkey: RegisterHotKey on Windows, Carbon RegisterEventHotKey on macOS.

Neither needs special permissions. Elsewhere (or if registration fails) the main
window falls back to an in-app shortcut.
"""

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


# macOS virtual key codes (Carbon kVK_*): US layout positions
_MAC_KEYS = {
    **dict(zip("ASDFHGZXCV", (0x00, 0x01, 0x02, 0x03, 0x04, 0x05, 0x06, 0x07, 0x08, 0x09))),
    "B": 0x0B, "Q": 0x0C, "W": 0x0D, "E": 0x0E, "R": 0x0F, "Y": 0x10, "T": 0x11, "O": 0x1F, "U": 0x20,
    "I": 0x22, "P": 0x23, "L": 0x25, "J": 0x26, "K": 0x28, "N": 0x2D, "M": 0x2E,
    "1": 0x12, "2": 0x13, "3": 0x14, "4": 0x15, "6": 0x16, "5": 0x17, "9": 0x19, "7": 0x1A, "8": 0x1C, "0": 0x1D,
}
_MAC_FKEYS = (0x7A, 0x78, 0x63, 0x76, 0x60, 0x61, 0x62, 0x64, 0x65, 0x6D, 0x67, 0x6F,
              0x69, 0x6B, 0x71, 0x6A, 0x40, 0x4F, 0x50, 0x5A)  # F1..F20
_MAC_CMD, _MAC_SHIFT, _MAC_OPTION, _MAC_CONTROL = 0x100, 0x200, 0x800, 0x1000


def _to_mac(seq: str) -> tuple[int, int] | None:
    """'Ctrl+Alt+R' -> (Carbon modifiers, key code). Qt's Ctrl is ⌘ on macOS and Meta is ⌃."""
    ks = QKeySequence(seq)
    if ks.isEmpty():
        return None
    combo = ks[0]
    mods = combo.keyboardModifiers()
    k = combo.key()
    k = int(k.value) if hasattr(k, "value") else int(k)
    m = 0
    if mods & Qt.KeyboardModifier.ControlModifier:
        m |= _MAC_CMD
    if mods & Qt.KeyboardModifier.MetaModifier:
        m |= _MAC_CONTROL
    if mods & Qt.KeyboardModifier.AltModifier:
        m |= _MAC_OPTION
    if mods & Qt.KeyboardModifier.ShiftModifier:
        m |= _MAC_SHIFT
    if Qt.Key.Key_F1.value <= k <= Qt.Key.Key_F20.value:
        return m, _MAC_FKEYS[k - Qt.Key.Key_F1.value]
    code = _MAC_KEYS.get(chr(k)) if 0 < k < 128 else None
    return (m, code) if code is not None else None


class _CarbonHotkey:
    """One global hotkey through Carbon's event manager (delivered on the main thread)."""

    def __init__(self, on_press):
        import ctypes

        self._ct = ctypes
        self.carbon = ctypes.CDLL("/System/Library/Frameworks/Carbon.framework/Carbon")

        class EventTypeSpec(ctypes.Structure):
            _fields_ = [("eventClass", ctypes.c_uint32), ("eventKind", ctypes.c_uint32)]

        class EventHotKeyID(ctypes.Structure):
            _fields_ = [("signature", ctypes.c_uint32), ("id", ctypes.c_uint32)]

        self._EventHotKeyID = EventHotKeyID
        handler_t = ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)
        c = self.carbon
        c.GetApplicationEventTarget.restype = ctypes.c_void_p
        c.InstallEventHandler.argtypes = [ctypes.c_void_p, handler_t, ctypes.c_ulong,
                                          ctypes.POINTER(EventTypeSpec), ctypes.c_void_p,
                                          ctypes.POINTER(ctypes.c_void_p)]
        c.InstallEventHandler.restype = ctypes.c_int32
        c.RegisterEventHotKey.argtypes = [ctypes.c_uint32, ctypes.c_uint32, EventHotKeyID, ctypes.c_void_p,
                                          ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p)]
        c.RegisterEventHotKey.restype = ctypes.c_int32
        c.UnregisterEventHotKey.argtypes = [ctypes.c_void_p]
        c.UnregisterEventHotKey.restype = ctypes.c_int32

        def _handler(_call_ref, _event, _user):
            on_press()
            return 0

        self._handler = handler_t(_handler)  # keep a reference: Carbon holds a raw pointer to it
        spec = EventTypeSpec(_fourcc("keyb"), 5)  # kEventClassKeyboard, kEventHotKeyPressed
        self._handler_ref = ctypes.c_void_p()
        err = c.InstallEventHandler(c.GetApplicationEventTarget(), self._handler, 1, ctypes.byref(spec),
                                    None, ctypes.byref(self._handler_ref))
        if err:
            raise OSError(f"InstallEventHandler failed ({err})")
        self._hotkey_ref: object | None = None

    def register(self, modifiers: int, keycode: int) -> bool:
        self.unregister()
        ref = self._ct.c_void_p()
        err = self.carbon.RegisterEventHotKey(keycode, modifiers, self._EventHotKeyID(_fourcc("MtNt"), 1),
                                              self.carbon.GetApplicationEventTarget(), 0, self._ct.byref(ref))
        if err:
            return False
        self._hotkey_ref = ref
        return True

    def unregister(self) -> None:
        if self._hotkey_ref is not None:
            self.carbon.UnregisterEventHotKey(self._hotkey_ref)
            self._hotkey_ref = None


def _fourcc(code: str) -> int:
    return int.from_bytes(code.encode("ascii"), "big")


class GlobalHotkey(QObject, QAbstractNativeEventFilter):
    activated = Signal()

    def __init__(self, parent: QObject | None = None):
        QObject.__init__(self, parent)
        QAbstractNativeEventFilter.__init__(self)
        self._registered = False
        self._installed = False
        self._carbon: _CarbonHotkey | None = None
        self.error: str | None = None

    def set(self, seq: str) -> bool:
        """(Re)register the hotkey. Returns False if it's unsupported or taken by another app."""
        self.clear()
        self.error = None
        if not seq:
            return False
        if sys.platform == "darwin":
            return self._set_mac(seq)
        if sys.platform != "win32":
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

    def _set_mac(self, seq: str) -> bool:
        parsed = _to_mac(seq)
        if parsed is None:
            self.error = f"{seq} can't be used as a global hotkey; use letters, digits or F-keys."
            return False
        try:
            if self._carbon is None:
                self._carbon = _CarbonHotkey(self.activated.emit)
            if not self._carbon.register(*parsed):
                self.error = f"{seq} is already used by another app."
                return False
        except Exception as e:
            self.error = f"global hotkeys unavailable ({e})"
            return False
        self._registered = True
        return True

    def clear(self) -> None:
        if self._carbon is not None:
            self._carbon.unregister()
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

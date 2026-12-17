"""'Listen to' and 'Microphone' pickers with live level meters."""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import QComboBox, QGridLayout, QLabel, QToolButton, QWidget

from ..audio.devices import LevelMonitor, find, list_devices
from ..config import IS_MAC, Settings
from . import theme
from .common import LevelMeter
from .icons import icon

SYSTEM, MIC = "system", "mic"


class DeviceSelector(QWidget):
    """Edits settings.loopback_device / settings.mic_device (saved immediately).

    While monitoring, each picker opens its device just to show a level, so you can play
    something or talk and see which channel is live before starting a recording.
    """

    changed = Signal()

    def __init__(self, settings: Settings, parent: QWidget | None = None):
        super().__init__(parent)
        self.settings = settings
        self._monitors: dict[str, LevelMonitor] = {}
        self._monitoring = False
        self._locked = False

        self.system_combo = QComboBox()
        self.mic_combo = QComboBox()
        for c in (self.system_combo, self.mic_combo):
            c.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            c.setMinimumContentsLength(28)
        self.system_meter = LevelMeter()
        self.mic_meter = LevelMeter()
        self.refresh_btn = QToolButton()
        self.refresh_btn.setIcon(icon("refresh"))
        theme.set_variant(self.refresh_btn, "icon")
        self.refresh_btn.setToolTip("Re-scan audio devices (e.g. after plugging in a headset)")
        self.refresh_btn.clicked.connect(lambda: self.reload(refresh=True))
        self.warning = QLabel()
        self.warning.setWordWrap(True)
        theme.set_role(self.warning, "warning")
        self.warning.hide()

        system_label = QLabel("Listen to:")
        system_label.setToolTip(
            "Everything your Mac plays, or just one app (e.g. Microsoft Teams). The other participants are "
            "recorded from here." if IS_MAC else
            "The output your meeting app plays through. The other participants are recorded "
            "from here.\nTeams: Settings → Devices → Speaker.")
        mic_label = QLabel("Microphone:")
        mic_label.setToolTip("Your voice. Teams: Settings → Devices → Microphone.")

        g = QGridLayout(self)
        g.setContentsMargins(0, 0, 0, 0)
        g.addWidget(system_label, 0, 0)
        g.addWidget(self.system_combo, 0, 1)
        g.addWidget(self.refresh_btn, 0, 2)
        g.addWidget(self.system_meter, 1, 1)
        g.addWidget(mic_label, 2, 0)
        g.addWidget(self.mic_combo, 2, 1)
        g.addWidget(self.mic_meter, 3, 1)
        g.addWidget(self.warning, 4, 0, 1, 3)
        g.setColumnStretch(1, 1)
        g.setVerticalSpacing(4)

        self.system_combo.currentIndexChanged.connect(lambda: self._picked(SYSTEM))
        self.mic_combo.currentIndexChanged.connect(lambda: self._picked(MIC))

        self._timer = QTimer(self, interval=50)
        self._timer.timeout.connect(self._tick)
        self.reload()

    # ------------------------------------------------------------------ devices
    def reload(self, refresh: bool = False) -> None:
        was = self._monitoring
        self.stop_monitoring()
        try:
            devs = list_devices(refresh=refresh, saved_system=self.settings.loopback_device)
        except Exception as e:  # audio stack unavailable
            self._warn(f"Could not list audio devices: {e}")
            return
        warnings = []
        if IS_MAC:  # the default entry *is* "All system audio"
            self._fill(self.system_combo, devs.system, None, self.settings.loopback_device,
                       devs.default_system or "Default", warnings, "app or device")
        else:
            self._fill(self.system_combo, devs.system, devs.default_system, self.settings.loopback_device,
                       "Default output", warnings, "output")
        self._fill(self.mic_combo, devs.microphones, devs.default_mic, self.settings.mic_device,
                   "Default microphone", warnings, "microphone")
        if devs.problem:
            warnings.append(devs.problem)
        self._warn(" ".join(warnings))
        if was:
            self.start_monitoring()

    def _fill(self, combo: QComboBox, names: list[str], default: str | None, saved: str | None,
              default_label: str, warnings: list[str], kind: str) -> None:
        combo.blockSignals(True)
        combo.clear()
        combo.addItem(f"{default_label} ({_short(default)})" if default else default_label, None)
        for n in names:
            combo.addItem(_short(n), n)
            combo.setItemData(combo.count() - 1, n, Qt.ItemDataRole.ToolTipRole)
        match = find(names, saved)
        if match:
            combo.setCurrentIndex(names.index(match) + 1)
        else:
            combo.setCurrentIndex(0)
            if saved:
                state = "isn't running or connected" if IS_MAC else "isn't connected"
                warnings.append(f"The saved {kind} “{saved}” {state}; the default will be used.")
        combo.blockSignals(False)

    def _warn(self, text: str) -> None:
        self.warning.setText(text)
        self.warning.setVisible(bool(text))

    def _picked(self, which: str) -> None:
        combo = self.system_combo if which == SYSTEM else self.mic_combo
        value = combo.currentData()
        if which == SYSTEM:
            self.settings.loopback_device = value
        else:
            self.settings.mic_device = value
        self.settings.save()
        self._warn("")
        if self._monitoring:
            self._restart_monitor(which)
        self.changed.emit()

    def selected(self) -> tuple[str | None, str | None]:
        """(system device, mic device) as they will be used now (None = default)."""
        return self.system_combo.currentData(), self.mic_combo.currentData()

    # ------------------------------------------------------------------ meters
    def set_locked(self, locked: bool) -> None:
        """Lock the pickers (during a recording)."""
        self._locked = locked
        for w in (self.system_combo, self.mic_combo, self.refresh_btn):
            w.setEnabled(not locked)

    def start_monitoring(self) -> None:
        if self._monitoring:
            return
        self._monitoring = True
        for which in (SYSTEM, MIC):
            self._restart_monitor(which)
        self._timer.start()

    def stop_monitoring(self) -> None:
        self._monitoring = False
        self._timer.stop()
        for m in self._monitors.values():
            m.stop()
        self._monitors.clear()
        self.system_meter.set_rms(0)
        self.mic_meter.set_rms(0)

    def _restart_monitor(self, which: str) -> None:
        old = self._monitors.pop(which, None)
        if old:
            old.stop()
        system, mic = self.selected()
        try:
            mon = LevelMonitor.for_system(system) if which == SYSTEM else LevelMonitor.for_mic(mic)
            mon.start()
            self._monitors[which] = mon
        except Exception as e:
            self._warn(f"Can't open the {'output' if which == SYSTEM else 'microphone'}: {e}")

    def show_levels(self, levels: dict[str, float]) -> None:
        """Feed levels from an active recording instead of the monitors."""
        self.system_meter.set_rms(levels.get(SYSTEM, 0.0))
        self.mic_meter.set_rms(levels.get(MIC, 0.0))

    def _tick(self) -> None:
        self.show_levels({k: m.level for k, m in self._monitors.items()})


def _short(name: str | None) -> str:
    """'SteelSeries Sonar - Chat (SteelSeries Sonar Virtual Audio Device) [Loopback]' -> shorter."""
    if not name:
        return ""
    n = name.replace(" [Loopback]", "")
    if n.endswith(")") and " (" in n:
        head = n.rpartition(" (")[0]
        # keep the part in parentheses when it is the informative bit, e.g. "Headphones (Arctis Nova Elite)"
        if len(head) < 16:
            return n
        return head
    return n

"""Start MeetNotes (hidden, in the tray) when the user signs in.

The state lives in the OS, not in config.json, so the installer's checkbox and the Settings toggle
are the same thing: the "MeetNotes" value under HKCU\\...\\Run on Windows, a LaunchAgent on macOS."""

from __future__ import annotations

import os
import plistlib
import subprocess
import sys
from pathlib import Path

NAME = "MeetNotes"
LABEL = "app.meetnotes.autostart"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def supported() -> bool:
    return sys.platform in ("win32", "darwin")


def command() -> list[str]:
    """How to start the app hidden. The installed app's launcher sets MEETNOTES_LAUNCHER."""
    launcher = os.environ.get("MEETNOTES_LAUNCHER")
    if launcher:
        if sys.platform == "darwin" and launcher.endswith(".app"):
            return ["/usr/bin/open", "-g", "-a", launcher, "--args", "--hidden"]
        return [launcher, "--hidden"]
    exe = Path(sys.executable)
    if sys.platform == "win32" and exe.name.lower() == "python.exe" and exe.with_name("pythonw.exe").exists():
        exe = exe.with_name("pythonw.exe")  # no console window
    return [str(exe), "-m", "meetnotes.ui.app", "--hidden"]


def _plist_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def is_enabled() -> bool:
    if sys.platform == "win32":
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
                winreg.QueryValueEx(k, NAME)
            return True
        except OSError:
            return False
    if sys.platform == "darwin":
        return _plist_path().exists()
    return False


def set_enabled(on: bool) -> None:
    if sys.platform == "win32":
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
            if on:
                winreg.SetValueEx(k, NAME, 0, winreg.REG_SZ, subprocess.list2cmdline(command()))
            else:
                try:
                    winreg.DeleteValue(k, NAME)
                except FileNotFoundError:
                    pass
    elif sys.platform == "darwin":
        path = _plist_path()
        if on:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(plistlib.dumps({"Label": LABEL, "ProgramArguments": command(), "RunAtLoad": True}))
        else:
            path.unlink(missing_ok=True)

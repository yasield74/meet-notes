"""Desktop app entry point: `meetnotes-app` (or `meetnotes app`)."""

from __future__ import annotations

import getpass
import sys

APP_ID = "MeetNotes.Desktop"


def _server_name() -> str:
    return f"meetnotes-{getpass.getuser()}"


def main() -> int:
    from PySide6.QtNetwork import QLocalServer, QLocalSocket
    from PySide6.QtWidgets import QApplication

    if sys.platform == "win32":
        import ctypes

        # own taskbar identity, so Windows shows our icon instead of python's
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)

    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName("MeetNotes")
    app.setQuitOnLastWindowClosed(False)  # keep running in the tray

    # single instance: a second launch just brings the first window forward
    sock = QLocalSocket()
    sock.connectToServer(_server_name())
    if sock.waitForConnected(300):
        sock.write(b"show")
        sock.flush()
        sock.waitForBytesWritten(300)
        return 0

    from ..services import open_services
    from . import theme
    from .common import app_icon
    from .main_window import MainWindow

    from .setup_dialog import run_startup_checks

    svc = open_services()
    theme.apply(app, svc.settings.theme_mode, svc.settings.theme_color)
    app.setWindowIcon(app_icon())
    # Ollama is required (install it, or don't start); the speaker model is optional.
    if "--skip-setup" not in sys.argv and not run_startup_checks(svc.settings):
        return 1
    win = MainWindow(svc)

    server = QLocalServer(app)
    QLocalServer.removeServer(_server_name())  # stale socket from a crash
    server.listen(_server_name())
    server.newConnection.connect(lambda: (server.nextPendingConnection(), win.bring_to_front()))

    svc.queue.start()
    if "--hidden" not in sys.argv:
        win.show()
    rc = app.exec()
    svc.queue.stop(timeout=1)
    return rc


if __name__ == "__main__":
    sys.exit(main())

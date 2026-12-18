"""Startup checks, before the main window opens.

- Ollama is required: if it is missing the user can install it (we do it, or they do it from the
  download page); if they decline, the app does not start.
- The speaker model is optional: without a Hugging Face token the user can continue without
  speaker identification (transcripts then say "You" and "Others")."""

from __future__ import annotations

import sys
import threading
from collections.abc import Callable

from PySide6.QtCore import QObject, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
)

from .. import setup_check as sc
from ..config import Settings
from . import theme
from .icons import icon


# ---------------------------------------------------------------- building blocks
class _Dialog(QDialog):
    """Icon, title, text and a row of buttons; exec() returns the key of the button pressed."""

    def __init__(self, icon_name: str, title: str, text: str, tone: str = "primary"):
        super().__init__()
        self.setWindowTitle("MeetNotes")
        self.choice: str | None = None
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 24, 24, 20)
        lay.setSpacing(12)
        badge = QLabel()
        badge.setPixmap(icon(icon_name, tone).pixmap(32, 32))
        lay.addWidget(badge)
        lay.addWidget(theme.set_role(QLabel(title), "title-large"))
        self.text = theme.set_role(QLabel(text), "body")
        self.text.setWordWrap(True)
        self.text.setTextFormat(Qt.TextFormat.RichText)
        self.text.setOpenExternalLinks(True)
        lay.addWidget(self.text)
        self.extra = QVBoxLayout()
        lay.addLayout(self.extra)
        lay.addSpacing(8)
        self.buttons = QHBoxLayout()
        self.buttons.addStretch(1)
        lay.addLayout(self.buttons)
        self.setFixedWidth(540)

    def button(self, key: str, text: str, variant: str = "text", default: bool = False) -> QPushButton:
        b = QPushButton(text)
        theme.set_variant(b, variant)
        b.setDefault(default)
        b.clicked.connect(lambda: self._pick(key))
        self.buttons.addWidget(b)
        return b

    def _pick(self, key: str) -> None:
        self.choice = key
        self.accept()

    def ask(self) -> str:
        self.exec()
        return self.choice or "quit"   # closing the window counts as quitting


class _Bridge(QObject):
    progress = Signal(str, float)      # fraction < 0 means "unknown"
    done = Signal(object)              # None, or the exception


class _ProgressDialog(QDialog):
    """Runs fn(progress, cancelled) on a thread while showing its progress."""

    def __init__(self, title: str):
        super().__init__()
        self.setWindowTitle("MeetNotes")
        self.setFixedWidth(460)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 24, 24, 20)
        lay.setSpacing(12)
        lay.addWidget(theme.set_role(QLabel(title), "title"))
        self.label = theme.set_role(QLabel("Starting…"), "muted")
        self.label.setWordWrap(True)
        lay.addWidget(self.label)
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setRange(0, 0)
        lay.addWidget(self.bar)
        row = QHBoxLayout()
        row.addStretch(1)
        self.cancel_btn = QPushButton("Cancel")
        theme.set_variant(self.cancel_btn, "text")
        self.cancel_btn.clicked.connect(self._cancel)
        row.addWidget(self.cancel_btn)
        lay.addLayout(row)
        self._cancelled = threading.Event()
        self.error: BaseException | None = None

    def _cancel(self) -> None:
        self._cancelled.set()
        self.cancel_btn.setEnabled(False)
        self.label.setText("Stopping…")

    def reject(self) -> None:  # Esc / window close
        self._cancel()

    def _on_progress(self, text: str, frac: float) -> None:
        if not self._cancelled.is_set():
            self.label.setText(text)
        if frac < 0:
            self.bar.setRange(0, 0)
        else:
            self.bar.setRange(0, 1000)
            self.bar.setValue(int(frac * 1000))

    def _on_done(self, err) -> None:
        self.error = err
        self.done(0)

    def run(self, fn: Callable[[sc.Progress, sc.Cancelled], None]) -> BaseException | None:
        bridge = _Bridge()
        bridge.progress.connect(self._on_progress)
        bridge.done.connect(self._on_done)

        def work():
            try:
                fn(lambda t, f: bridge.progress.emit(t, -1.0 if f is None else f), self._cancelled.is_set)
                err = sc.Aborted() if self._cancelled.is_set() else None
            except BaseException as e:  # noqa: BLE001 - reported to the user
                err = e
            bridge.done.emit(err)

        threading.Thread(target=work, daemon=True).start()
        self.exec()
        return self.error


def _run(title: str, fn) -> BaseException | None:
    return _ProgressDialog(title).run(fn)


def _failed(title: str, err: BaseException) -> bool:
    """Show an error; True to retry, False to quit."""
    d = _Dialog("error", title, f"{err}", tone="error")
    d.button("quit", "Quit MeetNotes")
    d.button("retry", "Try again", "filled", default=True)
    return d.ask() == "retry"


# ---------------------------------------------------------------- Ollama
def _start(path, host: str):
    def fn(progress, cancelled):
        progress("Starting Ollama…", None)
        sc.start_ollama(path)
        if not sc.wait_running(host, 45, cancelled) and not cancelled():
            raise RuntimeError(f"Ollama was started but is not answering at {host}.")
    return fn


def _install(host: str):
    def fn(progress, cancelled):
        path = sc.install_ollama(progress, cancelled)
        _start(path, host)(progress, cancelled)
    return fn


def ensure_ollama(settings: Settings) -> bool:
    """Make sure Ollama runs and has the summary model. False means the user chose to quit."""
    host = settings.ollama_host
    while not sc.ollama_running(host):
        path = sc.find_ollama()
        if path is not None:
            err = _run("Starting Ollama", _start(path, host))
            if err is None:
                break
            if isinstance(err, sc.Aborted) or not _failed("Ollama didn't start", err):
                return False
            continue

        d = _Dialog("download", "MeetNotes needs Ollama",
                    "MeetNotes writes summaries with <b>Ollama</b>, a free app that runs AI models on "
                    "this computer, so your meetings never leave it. Ollama isn't installed yet.<br><br>"
                    + ("MeetNotes can download and install it for you (about "
                       + ("2 GB" if sys.platform == "win32" else "250 MB")
                       + "), or you can install it yourself from "
                       if sc.can_auto_install() else "Install it from ")
                    + f'<a href="{sc.DOWNLOAD_PAGE}">{sc.DOWNLOAD_PAGE}</a>.<br><br>'
                    "MeetNotes can't work without it.")
        d.button("quit", "Quit MeetNotes")
        d.button("page", "Get it myself", "tonal")
        if sc.can_auto_install():
            d.button("install", "Install for me", "filled", default=True)
        choice = d.ask()
        if choice == "quit":
            return False
        if choice == "page":
            QDesktopServices.openUrl(QUrl(sc.DOWNLOAD_PAGE))
            w = _Dialog("hourglass_top", "Install Ollama, then continue",
                        "Run the installer from the page that just opened. When it has finished, "
                        "click <b>Continue</b>.")
            w.button("quit", "Quit MeetNotes")
            w.button("continue", "Continue", "filled", default=True)
            if w.ask() == "quit":
                return False
            continue
        err = _run("Installing Ollama", _install(host))
        if err is not None and (isinstance(err, sc.Aborted) or not _failed("Ollama couldn't be installed", err)):
            return False

    return _ensure_models(settings)


def _ensure_models(settings: Settings) -> bool:
    host, model = settings.ollama_host, settings.llm_model
    while True:
        try:
            if sc.has_model(host, model):
                return True
        except Exception as e:  # noqa: BLE001
            if not _failed("Couldn't talk to Ollama", e):
                return False
            continue
        d = _Dialog("download", "Download the summary model",
                    f"Ollama is ready. MeetNotes writes summaries with the model <b>{model}</b>, "
                    "which needs to be downloaded once (several GB; it can take a while). "
                    "After that everything runs offline.<br><br>"
                    "You can pick another model later in Settings.")
        d.button("quit", "Quit MeetNotes")
        d.button("pull", "Download", "filled", default=True)
        if d.ask() == "quit":
            return False

        def fn(progress, cancelled):
            sc.pull_model(host, model, progress, cancelled)
            try:  # the small model behind "Ask your meetings"; not required to start
                if not sc.has_model(host, settings.embed_model):
                    sc.pull_model(host, settings.embed_model, progress, cancelled)
            except sc.Aborted:
                raise
            except Exception:
                pass

        err = _run(f"Downloading {model}", fn)
        if err is not None and (isinstance(err, sc.Aborted) or not _failed("The download failed", err)):
            return False


# ---------------------------------------------------------------- speaker identification
def offer_speaker_setup(settings: Settings) -> None:
    """If speaker identification is on but can't run, ask for a token or turn it off. Never blocks start."""
    if not settings.diarize or sc.speaker_model_ready(settings):
        return
    model = settings.diarization_model
    d = _Dialog("record_voice_over", "Identify who is speaking?",
                "MeetNotes can tell the other people in a meeting apart (Speaker 1, Speaker 2…). "
                "The model that does this is free, but its download needs a Hugging Face token, once:"
                "<ol>"
                "<li>Create a free account at huggingface.co.</li>"
                f'<li>Open <a href="https://huggingface.co/{model}">{model}</a> and accept its terms.</li>'
                f'<li>Create a token (type "Read") at <a href="{sc.HF_TOKENS_PAGE}">{sc.HF_TOKENS_PAGE}</a> '
                "and paste it below.</li></ol>"
                "Without it, MeetNotes still works: transcripts and summaries label people as "
                "<b>You</b> and <b>Others</b>. You can change this later in Settings.")
    token = QLineEdit()
    token.setPlaceholderText("hf_…")
    token.setEchoMode(QLineEdit.EchoMode.Password)
    d.extra.addWidget(token)
    d.button("skip", "Continue without")
    save = d.button("save", "Save token", "filled", default=True)
    save.setEnabled(False)
    token.textChanged.connect(lambda t: save.setEnabled(bool(t.strip())))
    choice = d.ask()
    if choice == "save" and token.text().strip():
        settings.hf_token = token.text().strip()
        settings.save()
    elif choice in ("skip", "quit"):  # closing the window means "not now" too
        settings.diarize = False
        settings.save()


def run_startup_checks(settings: Settings) -> bool:
    """False if the app should not start."""
    if not ensure_ollama(settings):
        return False
    offer_speaker_setup(settings)
    return True

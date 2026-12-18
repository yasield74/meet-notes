"""Settings: general, meetings, audio devices, transcription, summary, storage."""

from __future__ import annotations

import shutil
from importlib import resources

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QKeySequence
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QKeySequenceEdit,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ..config import IS_APPLE_SILICON, IS_MAC
from ..services import Services
from . import theme
from .common import list_ollama_models, list_prompt_templates, open_path
from .devices_widget import DeviceSelector
from .icons import icon

THEME_MODES = [("Follow system", "system"), ("Light", "light"), ("Dark", "dark")]
THEME_COLORS = [("System accent", "system"), ("Purple", "#6750A4"), ("Blue", "#0061A4"), ("Teal", "#006A6A"),
                ("Green", "#386A20"), ("Amber", "#7D5700"), ("Red", "#B3261E"), ("Pink", "#984061")]

WHISPER_MODELS = ["large-v3-turbo", "large-v3", "distil-large-v3", "medium.en", "small.en", "base.en"]


def _hint(text: str) -> QLabel:
    lbl = QLabel(text)
    lbl.setWordWrap(True)
    theme.set_role(lbl, "muted")
    lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
    lbl.setOpenExternalLinks(True)
    return lbl


class SettingsDialog(QDialog):
    def __init__(self, svc: Services, parent: QWidget | None = None):
        super().__init__(parent)
        self.svc = svc
        s = svc.settings
        self.setWindowTitle("Settings")
        self.resize(640, 520)
        tabs = QTabWidget()

        # ---- general
        general = QWidget()
        f = QFormLayout(general)
        self.my_name = QLineEdit(s.my_name)
        f.addRow("Your name:", self.my_name)
        f.addRow("", _hint("Your microphone track is labeled with this name, and the summary uses it to "
                           "find your tasks. Use the name colleagues call you."))
        self.process_after = QCheckBox("Transcribe and summarize automatically when a recording stops")
        self.process_after.setChecked(s.process_after_recording)
        f.addRow("", self.process_after)
        self.close_to_tray = QCheckBox("Keep running in the tray when the window is closed")
        self.close_to_tray.setChecked(s.close_to_tray)
        f.addRow("", self.close_to_tray)
        from .. import autostart

        self.autostart = QCheckBox("Start MeetNotes when I sign in (in the tray, so meetings are detected)")
        self.autostart.setChecked(autostart.is_enabled())
        self.autostart.setVisible(autostart.supported())
        f.addRow("", self.autostart)
        self.hotkey = QKeySequenceEdit(QKeySequence(s.hotkey))
        self.hotkey.setMaximumSequenceLength(1)
        clear = QToolButton(text="Clear")
        clear.clicked.connect(self.hotkey.clear)
        row = QHBoxLayout()
        row.addWidget(self.hotkey, 1)
        row.addWidget(clear)
        f.addRow("Start/stop hotkey:", row)
        f.addRow("", _hint("Works from any app, even when MeetNotes is hidden."
                           + (" On a Mac, Ctrl here means ⌘ (Command)." if IS_MAC else "")))

        # appearance (previewed live, reverted on Cancel)
        self._orig_theme = (s.theme_mode, s.theme_color)
        self.theme_mode = QComboBox()
        for label, value in THEME_MODES:
            self.theme_mode.addItem(label, value)
        self.theme_mode.setCurrentIndex(max(0, self.theme_mode.findData(s.theme_mode)))
        self.theme_color = QComboBox()
        for label, value in THEME_COLORS:
            self.theme_color.addItem(self._swatch(value), label, value)
        if self.theme_color.findData(s.theme_color) < 0:
            self.theme_color.addItem(self._swatch(s.theme_color), s.theme_color.upper(), s.theme_color)
        self.theme_color.addItem(icon("palette"), "Custom…", "custom")
        self.theme_color.setCurrentIndex(max(0, self.theme_color.findData(s.theme_color)))
        self._last_color = self.theme_color.currentIndex()
        self.theme_mode.currentIndexChanged.connect(self._preview_theme)
        self.theme_color.currentIndexChanged.connect(self._color_picked)
        f.addRow("Theme:", self.theme_mode)
        f.addRow("Color:", self.theme_color)
        f.addRow("", _hint("“System accent” uses your " + ("macOS" if IS_MAC else "Windows") + " accent color."))
        tabs.addTab(general, "General")

        # ---- audio
        audio = QWidget()
        al = QVBoxLayout(audio)
        self.devices = DeviceSelector(s)
        al.addWidget(self.devices)
        al.addWidget(_hint("Changes are saved immediately and used for the next recording. " + (
            "<b>All system audio</b> works for any meeting app. Picking one app (e.g. Microsoft Teams) keeps "
            "notification sounds and music out of the recording. The first time, macOS asks to allow "
            "<i>Screen &amp; System Audio Recording</i>; only audio is kept." if IS_MAC else
            "<b>SteelSeries Sonar:</b> pick the channel Teams plays through, usually <i>Sonar - Chat</i>.")))
        al.addStretch(1)
        tabs.addTab(audio, "Audio")

        # ---- transcription
        tr = QWidget()
        f = QFormLayout(tr)
        self.whisper_model = QComboBox(editable=True)
        self.whisper_model.addItems(WHISPER_MODELS)
        self.whisper_model.setCurrentText(s.whisper_model)
        f.addRow("Whisper model:", self.whisper_model)
        f.addRow("", _hint("large-v3-turbo is fast and accurate on a GPU. On a laptop without one, "
                           "small.en is much faster."))
        self.whisper_backend = QComboBox()
        self.whisper_backend.addItem("mlx-whisper (Apple Silicon GPU)", "mlx")
        self.whisper_backend.addItem("faster-whisper", "faster-whisper")
        self.whisper_backend.setCurrentIndex(max(0, self.whisper_backend.findData(s.whisper_backend)))
        self.whisper_device = QComboBox()
        self.whisper_device.addItems(["auto", "cuda", "cpu"])
        self.whisper_device.setCurrentText(s.whisper_device)
        if IS_APPLE_SILICON:
            f.addRow("Engine:", self.whisper_backend)
        f.addRow("Device:", self.whisper_device)
        self.whisper_backend.currentIndexChanged.connect(
            lambda: self.whisper_device.setEnabled(self.whisper_backend.currentData() != "mlx"))
        self.whisper_device.setEnabled(self.whisper_backend.currentData() != "mlx")
        self.vocabulary = QPlainTextEdit("\n".join(s.vocabulary))
        self.vocabulary.setPlaceholderText("One per line, e.g.\nKubernetes\nACME Corp\nMaria Gonzalez")
        self.vocabulary.setMaximumHeight(110)
        f.addRow("Vocabulary:", self.vocabulary)
        f.addRow("", _hint("Names, products and acronyms Whisper should spell correctly."))
        self.diarize = QCheckBox("Identify who is speaking (pyannote)")
        self.diarize.setChecked(s.diarize)
        f.addRow("", self.diarize)
        self.hf_token = QLineEdit(s.hf_token or "")
        self.hf_token.setEchoMode(QLineEdit.EchoMode.Password)
        self.hf_token.setPlaceholderText("hf_…  (only needed once, to download the model)")
        f.addRow("Hugging Face token:", self.hf_token)
        f.addRow("", _hint('Accept the terms at <a href="https://huggingface.co/pyannote/speaker-diarization-'
                           'community-1">pyannote/speaker-diarization-community-1</a>, then create a read token '
                           'at <a href="https://huggingface.co/settings/tokens">huggingface.co/settings/tokens</a>.'))
        tabs.addTab(tr, "Transcription")

        # ---- summary
        sm = QWidget()
        f = QFormLayout(sm)
        self.ollama_host = QLineEdit(s.ollama_host)
        f.addRow("Ollama address:", self.ollama_host)
        self.llm_model = QComboBox(editable=True)
        models = list_ollama_models(s.ollama_host)
        self.llm_model.addItems(models)
        self.llm_model.setCurrentText(s.llm_model)
        f.addRow("Model:", self.llm_model)
        f.addRow("", _hint("Installed Ollama models are listed. Get more with <code>ollama pull &lt;name&gt;</code>."
                           if models else "Ollama isn't reachable, so installed models can't be listed. "
                                          "Start Ollama, or type a model name."))
        self.template = QComboBox()
        self.template.addItems(list_prompt_templates(s.data_dir))
        self.template.setCurrentText(s.prompt_template)
        edit_tpl = QPushButton("Edit templates…")
        edit_tpl.clicked.connect(self._edit_templates)
        row = QHBoxLayout()
        row.addWidget(self.template, 1)
        row.addWidget(edit_tpl)
        f.addRow("Prompt template:", row)
        self.max_ctx = QSpinBox()
        self.max_ctx.setRange(4096, 131072)
        self.max_ctx.setSingleStep(4096)
        self.max_ctx.setValue(s.llm_max_ctx)
        f.addRow("Max context (tokens):", self.max_ctx)
        f.addRow("", _hint("Longer meetings are summarized in parts. Raising this needs more GPU memory: "
                           "if summaries get very slow, lower it."))
        self.temperature = QDoubleSpinBox()
        self.temperature.setRange(0, 1.5)
        self.temperature.setSingleStep(0.1)
        self.temperature.setValue(s.llm_temperature)
        f.addRow("Temperature:", self.temperature)
        self.embed_model = QComboBox(editable=True)
        self.embed_model.addItems(sorted({s.embed_model, "nomic-embed-text", "mxbai-embed-large"}
                                         | {m for m in models if "embed" in m}))
        self.embed_model.setCurrentText(s.embed_model)
        f.addRow("Ask: embedding model:", self.embed_model)
        f.addRow("", _hint("Used to find the right passages when you ask questions. Install it once with "
                           "<code>ollama pull nomic-embed-text</code>."))
        tabs.addTab(sm, "Summary")

        # ---- meetings: detection, consent
        mt = QWidget()
        f = QFormLayout(mt)
        self.detect = QCheckBox("Offer to record when a meeting app starts using the microphone")
        self.detect.setChecked(s.detect_meetings)
        f.addRow(self.detect)
        self.detect_apps = QLineEdit(", ".join(s.detect_apps))
        f.addRow("Meeting apps:", self.detect_apps)
        f.addRow("", _hint("Parts of app names, separated by commas. Browsers are included for meetings on the "
                           "web. Games and Discord are left out so they don't trigger it."
                           + (" On a Mac, a prompt appears when the microphone is in use while one of these "
                              "apps is open." if IS_MAC else "")))
        self.auto_stop = QCheckBox("When that call ends, stop recording (after a 30-second countdown)")
        self.auto_stop.setChecked(s.auto_stop)
        f.addRow(self.auto_stop)
        if IS_MAC:
            f.addRow("", _hint("On a Mac the end of a call can't be detected yet: stop recording yourself."))
        self.detect_apps.setEnabled(s.detect_meetings)
        self.auto_stop.setEnabled(s.detect_meetings)
        self.detect.toggled.connect(self.detect_apps.setEnabled)
        self.detect.toggled.connect(self.auto_stop.setEnabled)
        f.addRow(QLabel(""))
        self.consent = QCheckBox("When recording starts, copy a consent message to paste into the meeting chat")
        self.consent.setChecked(s.consent_reminder)
        f.addRow(self.consent)
        self.consent_message = QPlainTextEdit(s.consent_message)
        self.consent_message.setMaximumHeight(70)
        f.addRow("Message:", self.consent_message)
        f.addRow("", _hint("Recording laws differ by country and state; many require everyone's consent. "
                           "The tray menu can also copy this message at any time."))
        tabs.insertTab(1, mt, "Meetings")

        # ---- storage
        st = QWidget()
        f = QFormLayout(st)
        path = QLineEdit(str(s.data_dir))
        path.setReadOnly(True)
        open_btn = QPushButton("Open")
        open_btn.clicked.connect(lambda: open_path(s.data_dir))
        row = QHBoxLayout()
        row.addWidget(path, 1)
        row.addWidget(open_btn)
        f.addRow("Data folder:", row)
        f.addRow("", _hint("To move it, set the MEETNOTES_HOME environment variable and move the folder."))
        self.audio_days = QSpinBox()
        self.audio_days.setRange(0, 3650)
        self.audio_days.setSpecialValueText("Never")
        self.audio_days.setSuffix(" days")
        self.audio_days.setValue(s.delete_audio_after_days)
        f.addRow("Delete audio after:", self.audio_days)
        f.addRow("", _hint("Audio takes about 230 MB per hour of meeting. Transcripts, summaries and notes are "
                           "always kept; only meetings that finished processing lose their audio."))
        reindex = QPushButton("Rebuild index from folders")
        reindex.clicked.connect(self._reindex)
        f.addRow("", reindex)
        tabs.addTab(st, "Storage")

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addWidget(tabs)
        lay.addWidget(buttons)
        tabs.currentChanged.connect(lambda i: self.devices.start_monitoring() if tabs.widget(i) is audio
                                    else self.devices.stop_monitoring())

    def done(self, r: int) -> None:
        self.devices.stop_monitoring()
        if r != QDialog.DialogCode.Accepted and self._theme_value() != self._orig_theme:
            theme.apply(QApplication.instance(), *self._orig_theme)
        super().done(r)

    # ------------------------------------------------------------------ appearance
    @staticmethod
    def _swatch(value: str):
        from PySide6.QtGui import QIcon, QPainter, QPixmap

        color = (theme.system_accent() or theme.FALLBACK_SEED) if value == "system" else value
        pm = QPixmap(32, 32)
        pm.fill(QColor(0, 0, 0, 0))
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QColor(0, 0, 0, 0))
        p.setBrush(QColor(color))
        p.drawEllipse(4, 4, 24, 24)
        p.end()
        return QIcon(pm)

    def _theme_value(self) -> tuple[str, str]:
        return self.theme_mode.currentData(), self.theme_color.currentData()

    def _color_picked(self, index: int) -> None:
        if self.theme_color.itemData(index) == "custom":
            start = QColor(theme.current().primary)
            c = QColorDialog.getColor(start, self, "Theme color")
            self.theme_color.blockSignals(True)
            if c.isValid():
                value = c.name()
                i = self.theme_color.findData(value)
                if i < 0:
                    i = self.theme_color.count() - 1  # just before "Custom…"
                    self.theme_color.insertItem(i, self._swatch(value), value.upper(), value)
                self.theme_color.setCurrentIndex(i)
            else:
                self.theme_color.setCurrentIndex(self._last_color)
            self.theme_color.blockSignals(False)
        self._last_color = self.theme_color.currentIndex()
        self._preview_theme()

    def _preview_theme(self) -> None:
        theme.apply(QApplication.instance(), *self._theme_value())

    def accept(self) -> None:
        s = self.svc.settings
        s.my_name = self.my_name.text().strip() or "You"
        s.process_after_recording = self.process_after.isChecked()
        s.close_to_tray = self.close_to_tray.isChecked()
        from .. import autostart

        if autostart.supported() and self.autostart.isChecked() != autostart.is_enabled():
            try:
                autostart.set_enabled(self.autostart.isChecked())
            except OSError as e:
                QMessageBox.warning(self, "MeetNotes", f"Couldn't change “Start when I sign in”: {e}")
        s.hotkey = self.hotkey.keySequence().toString(QKeySequence.SequenceFormat.PortableText)
        s.whisper_model = self.whisper_model.currentText().strip() or s.whisper_model
        s.whisper_device = self.whisper_device.currentText()
        if IS_APPLE_SILICON:
            s.whisper_backend = self.whisper_backend.currentData()
        s.vocabulary = [v.strip() for v in self.vocabulary.toPlainText().splitlines() if v.strip()]
        s.diarize = self.diarize.isChecked()
        s.hf_token = self.hf_token.text().strip() or None
        s.ollama_host = self.ollama_host.text().strip() or s.ollama_host
        s.llm_model = self.llm_model.currentText().strip() or s.llm_model
        s.prompt_template = self.template.currentText() or "general"
        s.llm_max_ctx = self.max_ctx.value()
        s.llm_temperature = round(self.temperature.value(), 2)
        s.embed_model = self.embed_model.currentText().strip() or s.embed_model
        s.detect_meetings = self.detect.isChecked()
        s.detect_apps = [a.strip() for a in self.detect_apps.text().split(",") if a.strip()]
        s.auto_stop = self.auto_stop.isChecked()
        s.consent_reminder = self.consent.isChecked()
        s.consent_message = self.consent_message.toPlainText().strip() or s.consent_message
        s.delete_audio_after_days = self.audio_days.value()
        s.theme_mode, s.theme_color = self._theme_value()
        s.save()
        super().accept()

    def _edit_templates(self) -> None:
        folder = self.svc.settings.data_dir / "prompts"
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / "custom.md"
        if not any(folder.glob("*.md")):
            with resources.as_file(resources.files("meetnotes.llm.prompts") / "general.md") as src:
                shutil.copy(src, target)
            QMessageBox.information(
                self, "Prompt templates",
                f"Created {target.name} from the built-in template. Edit it, save, and pick “custom” here.\n\n"
                "Any .md file in this folder becomes a template; a file named like a built-in one "
                "(e.g. general.md) replaces it.")
            self.template.addItem("custom")
        open_path(folder)

    def _reindex(self) -> None:
        r = self.svc.repo.reindex()
        QMessageBox.information(self, "Index rebuilt",
                                f"Indexed {r['indexed']} meetings, removed {r['removed']} missing ones.")

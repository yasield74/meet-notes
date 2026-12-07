"""Settings: general, audio devices, transcription, summary, storage."""

from __future__ import annotations

import shutil
from importlib import resources

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import (
    QCheckBox,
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

from ..config import IS_WINDOWS
from ..services import Services
from .common import list_ollama_models, list_prompt_templates, muted_color, open_path
from .devices_widget import DeviceSelector

WHISPER_MODELS = ["large-v3-turbo", "large-v3", "distil-large-v3", "medium.en", "small.en", "base.en"]


def _hint(text: str) -> QLabel:
    lbl = QLabel(text)
    lbl.setWordWrap(True)
    lbl.setStyleSheet(f"color: {muted_color()};")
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
        self.hotkey = QKeySequenceEdit(QKeySequence(s.hotkey))
        self.hotkey.setMaximumSequenceLength(1)
        clear = QToolButton(text="Clear")
        clear.clicked.connect(self.hotkey.clear)
        row = QHBoxLayout()
        row.addWidget(self.hotkey, 1)
        row.addWidget(clear)
        f.addRow("Start/stop hotkey:", row)
        f.addRow("", _hint("Works from any app, even when MeetNotes is hidden." if IS_WINDOWS else
                           "Works while MeetNotes is focused (global hotkeys on macOS come later)."))
        tabs.addTab(general, "General")

        # ---- audio
        audio = QWidget()
        al = QVBoxLayout(audio)
        self.devices = DeviceSelector(s)
        al.addWidget(self.devices)
        al.addWidget(_hint("Changes are saved immediately and used for the next recording. "
                           "<b>SteelSeries Sonar:</b> pick the channel Teams plays through, usually "
                           "<i>Sonar - Chat</i>."))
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
        self.whisper_device = QComboBox()
        self.whisper_device.addItems(["auto", "cuda", "cpu"])
        self.whisper_device.setCurrentText(s.whisper_device)
        f.addRow("Device:", self.whisper_device)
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
        tabs.addTab(sm, "Summary")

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
        super().done(r)

    def accept(self) -> None:
        s = self.svc.settings
        s.my_name = self.my_name.text().strip() or "You"
        s.process_after_recording = self.process_after.isChecked()
        s.close_to_tray = self.close_to_tray.isChecked()
        s.hotkey = self.hotkey.keySequence().toString(QKeySequence.SequenceFormat.PortableText)
        s.whisper_model = self.whisper_model.currentText().strip() or s.whisper_model
        s.whisper_device = self.whisper_device.currentText()
        s.vocabulary = [v.strip() for v in self.vocabulary.toPlainText().splitlines() if v.strip()]
        s.diarize = self.diarize.isChecked()
        s.hf_token = self.hf_token.text().strip() or None
        s.ollama_host = self.ollama_host.text().strip() or s.ollama_host
        s.llm_model = self.llm_model.currentText().strip() or s.llm_model
        s.prompt_template = self.template.currentText() or "general"
        s.llm_max_ctx = self.max_ctx.value()
        s.llm_temperature = round(self.temperature.value(), 2)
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

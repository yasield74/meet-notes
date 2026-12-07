"""Application settings, stored as JSON in the data folder."""

from __future__ import annotations

import json
import os
import platform
import sys
from pathlib import Path

from pydantic import BaseModel, Field

IS_WINDOWS = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"
IS_APPLE_SILICON = IS_MAC and platform.machine() == "arm64"


# Apps whose microphone use means "a meeting started" (matched against the app's id/path, any case).
# Browsers are included for Teams/Meet/Zoom on the web. Discord and games are left out on purpose.
DEFAULT_DETECT_APPS = (
    "teams", "zoom", "webex", "slack", "facetime", "gotomeeting", "bluejeans",
    "chrome", "msedge", "firefox", "brave", "safari", "arc", "opera", "vivaldi",
)


def default_data_dir() -> Path:
    env = os.environ.get("MEETNOTES_HOME")
    return Path(env) if env else Path.home() / "MeetNotes"


class Settings(BaseModel):
    data_dir: Path = Field(default_factory=default_data_dir)

    # --- audio ---
    mic_device: str | None = None        # name substring; None = system default
    loopback_device: str | None = None   # name substring of output device; None = default output
    my_name: str = "You"
    process_after_recording: bool = True

    # --- desktop app ---
    hotkey: str = "Ctrl+Alt+R"            # global start/stop recording shortcut ("" to disable)
    close_to_tray: bool = True            # closing the window keeps the app running in the tray
    theme_mode: str = "system"            # system | light | dark
    theme_color: str = "system"           # "system" (OS accent color) or a seed color like "#6750A4"

    # --- meeting detection ---
    detect_meetings: bool = True          # offer to record when a meeting app starts using the mic
    detect_apps: list[str] = Field(default_factory=lambda: list(DEFAULT_DETECT_APPS))
    auto_stop: bool = True                # offer to stop (with a countdown) when that call ends

    # --- consent / retention ---
    consent_reminder: bool = False        # copy a consent message to the clipboard when recording starts
    consent_message: str = ("Heads-up: I'm recording this meeting's audio to take notes. "
                            "Let me know if you'd rather I didn't.")
    delete_audio_after_days: int = 0      # 0 = keep audio forever; transcripts and summaries are always kept

    # --- transcription ---
    whisper_backend: str = "mlx" if IS_APPLE_SILICON else "faster-whisper"
    whisper_model: str = "large-v3-turbo"
    whisper_device: str = "auto"          # auto | cuda | cpu
    whisper_compute_type: str = "auto"    # auto | float16 | int8_float16 | int8
    language: str = "en"
    vocabulary: list[str] = Field(default_factory=list)  # names/acronyms to help Whisper

    # --- diarization ---
    diarize: bool = True
    diarization_model: str = "pyannote/speaker-diarization-community-1"
    hf_token: str | None = None           # falls back to HF_TOKEN env var

    # --- LLM ---
    ollama_host: str = "http://127.0.0.1:11434"
    llm_model: str = "qwen3:14b" if not IS_MAC else "qwen3:8b"
    llm_max_ctx: int = 24576               # context is sized per transcript up to this; longer = map-reduce
    llm_temperature: float = 0.2
    llm_think: bool = False
    chunk_minutes: int = 20               # map-reduce chunk size for long meetings
    prompt_template: str = "general"
    embed_model: str = "nomic-embed-text"  # for "Ask your meetings"

    @property
    def meetings_dir(self) -> Path:
        return self.data_dir / "meetings"

    @property
    def config_path(self) -> Path:
        return self.data_dir / "config.json"

    def resolved_hf_token(self) -> str | None:
        return self.hf_token or os.environ.get("HF_TOKEN") or os.environ.get("HUGGINGFACE_TOKEN")

    def save(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.config_path.write_text(self.model_dump_json(indent=2), encoding="utf-8")


def load_settings() -> Settings:
    data_dir = default_data_dir()
    path = data_dir / "config.json"
    if path.exists():
        data = json.loads(path.read_text(encoding="utf-8"))
        data["data_dir"] = str(data_dir)  # the folder holding config.json is the data folder (moving it works)
        return Settings.model_validate(data)
    s = Settings(data_dir=data_dir)
    s.save()
    return s

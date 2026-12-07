"""Environment check: GPU, models, Ollama, Hugging Face access, audio devices."""

from __future__ import annotations

import platform
import sys

from rich.console import Console
from rich.table import Table

from .config import IS_MAC, Settings

OK, WARN, FAIL = "[green]OK[/]", "[yellow]WARN[/]", "[red]FAIL[/]"


def run_checks(settings: Settings, console: Console | None = None) -> bool:
    console = console or Console()
    rows: list[tuple[str, str, str]] = []
    rows.append(("Python", OK, f"{sys.version.split()[0]} on {platform.system()} {platform.machine()}"))
    rows.append(("Data folder", OK, str(settings.data_dir)))

    # GPU / torch
    try:
        import torch

        if torch.cuda.is_available():
            rows.append(("PyTorch CUDA", OK, f"{torch.cuda.get_device_name(0)} · CUDA {torch.version.cuda}"))
        elif getattr(torch.backends, "mps", None) and torch.backends.mps.is_available():
            rows.append(("PyTorch", OK, "Apple Metal (MPS)"))
        else:
            rows.append(("PyTorch", WARN, "no GPU, using CPU (slower)"))
    except Exception as e:
        rows.append(("PyTorch", FAIL, repr(e)))

    # Whisper backend
    if settings.whisper_backend == "faster-whisper":
        try:
            from .transcribe.faster_whisper_backend import _expose_torch_cuda_dlls, resolve_device

            _expose_torch_cuda_dlls()
            device, compute = resolve_device(settings)
            rows.append(("Whisper", OK if device == "cuda" else WARN,
                         f"faster-whisper {settings.whisper_model} on {device} ({compute})"))
        except Exception as e:
            rows.append(("Whisper", FAIL, repr(e)))
    else:
        try:
            import importlib

            importlib.import_module("mlx_whisper")
            from .transcribe.mlx_backend import MLX_MODELS

            repo = MLX_MODELS.get(settings.whisper_model, settings.whisper_model)
            rows.append(("Whisper", OK, f"mlx-whisper {settings.whisper_model} ({repo}, downloads on first use)"))
        except Exception as e:
            rows.append(("Whisper", FAIL, f"mlx-whisper not available ({e}); run `uv sync`"))

    # Ollama
    try:
        import ollama

        client = ollama.Client(host=settings.ollama_host)
        names = [m.model for m in client.list().models]
        if any(n == settings.llm_model or n.split(":")[0] == settings.llm_model for n in names):
            rows.append(("Ollama", OK, f"{settings.llm_model} available"))
        else:
            rows.append(("Ollama", FAIL, f"model {settings.llm_model} missing: run `ollama pull {settings.llm_model}`"))
        if any(n.split(":")[0] == settings.embed_model.split(":")[0] for n in names):
            rows.append(("Ask", OK, f"{settings.embed_model} available"))
        else:
            rows.append(("Ask", WARN, f"to ask questions about meetings: `ollama pull {settings.embed_model}`"))
    except Exception as e:
        rows.append(("Ollama", FAIL, f"not reachable at {settings.ollama_host} ({e.__class__.__name__}); start Ollama"))

    # Diarization model
    if settings.diarize:
        token = settings.resolved_hf_token()
        cached = _hf_cached(settings.diarization_model)
        if cached:
            rows.append(("Speaker ID", OK, f"{settings.diarization_model} cached locally"))
        elif token:
            rows.append(("Speaker ID", WARN, "HF token set; model downloads on first use"))
        else:
            rows.append(("Speaker ID", FAIL,
                         f"needs HF_TOKEN once: accept terms at huggingface.co/{settings.diarization_model}"))

    # Audio devices
    try:
        import sounddevice as sd

        mic = sd.query_devices(kind="input")
        rows.append(("Microphone", OK, mic["name"]))
    except Exception as e:
        rows.append(("Microphone", FAIL, repr(e)))
    if IS_MAC:
        rows.extend(_mac_audio_rows(settings))
    else:
        try:
            from .audio.recorder import make_system_source

            src = make_system_source(settings)
            rows.append(("System audio", OK, src.describe()))
        except Exception as e:
            rows.append(("System audio", FAIL, str(e)))

    table = Table(title="MeetNotes doctor", show_lines=False)
    table.add_column("Check")
    table.add_column("Status")
    table.add_column("Details", overflow="fold")
    for r in rows:
        table.add_row(*r)
    console.print(table)
    return all(r[1] != FAIL for r in rows)


def _mac_audio_rows(settings: Settings) -> list[tuple[str, str, str]]:
    from .audio import mac_capture as mc

    rows = []
    version = platform.mac_ver()[0]
    major = int(version.split(".")[0]) if version else 0
    rows.append(("macOS", OK if major >= 14 else FAIL,
                 version + ("" if major >= 14 else " (MeetNotes needs macOS 14 Sonoma or later)")))
    if platform.machine() != "arm64":
        rows.append(("Mac model", FAIL, "Intel Macs aren't supported (PyTorch no longer ships for them)"))
    if mc.is_virtual_device(settings.loopback_device):
        rows.append(("System audio", OK, f"virtual device {settings.loopback_device}"))
        return rows
    cmd = mc.helper_command()
    if not cmd:
        rows.append(("System audio", FAIL, mc.MISSING_HINT))
        return rows
    rows.append(("Audio helper", OK, cmd[0]))
    try:
        if mc.screen_recording_allowed(cmd):
            target = settings.loopback_device or mc.ALL_SYSTEM_AUDIO
            rows.append(("System audio", OK, f"{target} (Screen & System Audio Recording allowed)"))
        else:
            rows.append(("System audio", WARN, "permission not granted yet: macOS asks on the first recording, "
                         "or allow it in System Settings → Privacy & Security → Screen & System Audio Recording"))
    except Exception as e:
        rows.append(("System audio", FAIL, str(e)))
    return rows


def _hf_cached(repo_id: str) -> bool:
    try:
        from huggingface_hub import scan_cache_dir

        return any(r.repo_id == repo_id for r in scan_cache_dir().repos)
    except Exception:
        return False

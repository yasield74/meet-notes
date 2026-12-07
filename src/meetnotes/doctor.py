"""Environment check: GPU, models, Ollama, Hugging Face access, audio devices."""

from __future__ import annotations

import platform
import sys

from rich.console import Console
from rich.table import Table

from .config import IS_WINDOWS, Settings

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
        rows.append(("Whisper", OK, f"mlx-whisper {settings.whisper_model}"))

    # Ollama
    try:
        import ollama

        client = ollama.Client(host=settings.ollama_host)
        names = [m.model for m in client.list().models]
        if any(n == settings.llm_model or n.split(":")[0] == settings.llm_model for n in names):
            rows.append(("Ollama", OK, f"{settings.llm_model} available"))
        else:
            rows.append(("Ollama", FAIL, f"model {settings.llm_model} missing: run `ollama pull {settings.llm_model}`"))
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
    try:
        from .audio.recorder import make_system_source

        src = make_system_source(settings)
        rows.append(("System audio", OK, src.describe()))
    except Exception as e:
        hint = "" if IS_WINDOWS else " (macOS: install BlackHole until the native helper ships)"
        rows.append(("System audio", FAIL, f"{e}{hint}"))

    table = Table(title="MeetNotes doctor", show_lines=False)
    table.add_column("Check")
    table.add_column("Status")
    table.add_column("Details", overflow="fold")
    for r in rows:
        table.add_row(*r)
    console.print(table)
    return all(r[1] != FAIL for r in rows)


def _hf_cached(repo_id: str) -> bool:
    try:
        from huggingface_hub import scan_cache_dir

        return any(r.repo_id == repo_id for r in scan_cache_dir().repos)
    except Exception:
        return False

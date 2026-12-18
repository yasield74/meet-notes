"""What the app needs before it can work: Ollama (installed, running, with the summary model) and,
optionally, the speaker model. No Qt here, so the CLI and tests can use it too."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from collections.abc import Callable
from pathlib import Path

from .config import Settings

DOWNLOAD_PAGE = "https://ollama.com/download"
INSTALLER_URL = {
    "win32": "https://ollama.com/download/OllamaSetup.exe",
    "darwin": "https://ollama.com/download/Ollama-darwin.zip",
}
HF_TOKENS_PAGE = "https://huggingface.co/settings/tokens"

Progress = Callable[[str, float | None], None]   # (message, fraction 0..1 or None if unknown)
Cancelled = Callable[[], bool]


class Aborted(Exception):
    """The user cancelled."""


# ---------------------------------------------------------------- Ollama: find / run
def ollama_running(host: str, timeout: float = 2.0) -> bool:
    try:
        with urllib.request.urlopen(host.rstrip("/") + "/api/version", timeout=timeout) as r:
            return r.status == 200
    except Exception:
        return False


def find_ollama() -> Path | None:
    """The Ollama executable (or app bundle on macOS), or None if it is not installed."""
    candidates: list[Path] = []
    if sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA")
        if local:
            candidates.append(Path(local) / "Programs" / "Ollama" / "ollama.exe")
        candidates.append(Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Ollama" / "ollama.exe")
    elif sys.platform == "darwin":
        candidates += [Path("/Applications/Ollama.app"), Path.home() / "Applications" / "Ollama.app"]
    found = shutil.which("ollama")
    if found:
        candidates.append(Path(found))
    if sys.platform == "darwin":
        candidates += [Path("/opt/homebrew/bin/ollama"), Path("/usr/local/bin/ollama")]
    return next((p for p in candidates if p.exists()), None)


def start_ollama(path: Path) -> None:
    """Start the Ollama server in the background (its tray/menu-bar app when there is one)."""
    if sys.platform == "darwin" and path.suffix == ".app":
        subprocess.Popen(["open", "-g", str(path)])
        return
    if sys.platform == "win32":
        tray = path.with_name("ollama app.exe")
        flags = subprocess.CREATE_NO_WINDOW | subprocess.DETACHED_PROCESS
        cmd = [str(tray)] if tray.exists() else [str(path), "serve"]
        subprocess.Popen(cmd, creationflags=flags, close_fds=True,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return
    subprocess.Popen([str(path), "serve"], start_new_session=True,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def wait_running(host: str, seconds: float, cancelled: Cancelled = lambda: False) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if ollama_running(host, timeout=1.0):
            return True
        if cancelled():
            return False
        time.sleep(0.5)
    return False


# ---------------------------------------------------------------- Ollama: install
def can_auto_install() -> bool:
    return sys.platform in INSTALLER_URL


def _download(url: str, dest: Path, progress: Progress, cancelled: Cancelled, what: str) -> None:
    req = urllib.request.Request(url, headers={"User-Agent": "MeetNotes"})
    with urllib.request.urlopen(req, timeout=30) as r, open(dest, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        done = 0
        while chunk := r.read(1 << 20):
            if cancelled():
                raise Aborted()
            f.write(chunk)
            done += len(chunk)
            if total:
                progress(f"Downloading {what}… {done / 1e6:,.0f} of {total / 1e6:,.0f} MB", done / total)
            else:
                progress(f"Downloading {what}… {done / 1e6:,.0f} MB", None)


def install_ollama(progress: Progress, cancelled: Cancelled) -> Path:
    """Download Ollama's official installer and install it for this user. Returns the executable."""
    url = INSTALLER_URL[sys.platform]
    tmp = Path(tempfile.mkdtemp(prefix="meetnotes-ollama-"))
    try:
        dest = tmp / url.rsplit("/", 1)[1]
        _download(url, dest, progress, cancelled, "Ollama")
        progress("Installing Ollama…", None)
        if sys.platform == "win32":
            # Inno Setup installer: installs per user, no administrator rights needed
            subprocess.run([str(dest), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/SP-"],
                           check=True, creationflags=subprocess.CREATE_NO_WINDOW)
        else:
            apps = Path("/Applications")
            if not os.access(apps, os.W_OK):
                apps = Path.home() / "Applications"
                apps.mkdir(exist_ok=True)
            subprocess.run(["ditto", "-x", "-k", str(dest), str(apps)], check=True)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    path = find_ollama()
    if path is None:
        raise RuntimeError("The installer finished, but Ollama was not found afterwards.")
    return path


# ---------------------------------------------------------------- Ollama: models
def installed_models(host: str) -> set[str]:
    with urllib.request.urlopen(host.rstrip("/") + "/api/tags", timeout=5) as r:
        data = json.load(r)
    names = set()
    for m in data.get("models", []):
        name = m.get("name") or m.get("model") or ""
        names.add(name)
        if name.endswith(":latest"):
            names.add(name[: -len(":latest")])
    return names


def has_model(host: str, model: str) -> bool:
    names = installed_models(host)
    return model in names or (":" not in model and f"{model}:latest" in names)


def pull_model(host: str, model: str, progress: Progress, cancelled: Cancelled) -> None:
    body = json.dumps({"model": model, "stream": True}).encode()
    req = urllib.request.Request(host.rstrip("/") + "/api/pull", data=body,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        for line in r:
            if cancelled():
                raise Aborted()
            if not line.strip():
                continue
            ev = json.loads(line)
            if ev.get("error"):
                raise RuntimeError(ev["error"])
            total, done = ev.get("total"), ev.get("completed")
            if total and done is not None:
                progress(f"Downloading {model}… {done / 1e9:.1f} of {total / 1e9:.1f} GB", done / total)
            else:
                progress(f"{model}: {ev.get('status', '')}", None)


# ---------------------------------------------------------------- speaker model (optional)
def speaker_model_ready(settings: Settings) -> bool:
    """True if speaker identification can run: the model is cached, or a token is set to fetch it."""
    if settings.resolved_hf_token():
        return True
    try:
        from huggingface_hub import try_to_load_from_cache

        return isinstance(try_to_load_from_cache(settings.diarization_model, "config.yaml"), str)
    except Exception:
        return False

"""Delete old audio (it's ~115 MB per hour per track); transcripts, summaries and notes are kept."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

from .pipeline.process import AUDIO_EXTS, write_meta
from .storage.repository import Repository


def audio_files(folder: Path) -> list[Path]:
    return [p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in AUDIO_EXTS] if folder.is_dir() else []


def purge_old_audio(repo: Repository, days: int, now: datetime | None = None,
                    dry_run: bool = False) -> list[tuple[str, int]]:
    """Delete the audio of finished meetings older than `days`. Returns [(meeting id, bytes freed)].

    Only meetings that are 'ready' (transcribed and summarized) are touched, so nothing
    waiting to be processed, or that failed, loses its audio.
    """
    if days <= 0:
        return []
    cutoff = ((now or datetime.now()) - timedelta(days=days)).isoformat(timespec="seconds")
    freed = []
    for m in repo.list_meetings(status="ready", limit=100000):
        if not m.get("started_at") or m["started_at"] >= cutoff:
            continue
        files = audio_files(repo.folder(m["id"]))
        if not files:
            continue
        size = sum(f.stat().st_size for f in files)
        if not dry_run:
            try:
                for f in files:
                    f.unlink(missing_ok=True)
            except OSError:  # open in the player (Windows locks it): try again next time
                continue
            write_meta(repo.folder(m["id"]), audio_deleted=datetime.now().isoformat(timespec="seconds"))
        freed.append((m["id"], size))
    return freed

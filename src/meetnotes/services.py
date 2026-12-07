"""Wires settings, database, repository and job queue together (shared by CLI and desktop UI)."""

from __future__ import annotations

from dataclasses import dataclass

from .config import Settings, load_settings
from .pipeline.queue import JobQueue
from .storage.db import Database
from .storage.repository import Repository


@dataclass
class Services:
    settings: Settings
    db: Database
    repo: Repository
    queue: JobQueue


def open_services(settings: Settings | None = None) -> Services:
    settings = settings or load_settings()
    settings.meetings_dir.mkdir(parents=True, exist_ok=True)
    db = Database(settings.data_dir / "meetnotes.db")
    repo = Repository(db, settings.meetings_dir)
    from .audio.recorder import recover_interrupted

    for folder in recover_interrupted(settings.meetings_dir):
        repo.ingest(folder)
    repo.ingest_new()  # pick up folders created outside the app (or before the database existed)
    return Services(settings, db, repo, JobQueue(settings, repo))

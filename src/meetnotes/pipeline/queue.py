"""Persistent background job queue for the processing pipeline.

Jobs live in the `jobs` table, so they survive restarts: a job that was
'running' when the app died is picked up again once its heartbeat is stale.
One worker runs jobs one at a time, since Whisper, pyannote and the LLM all
compete for the same GPU.

Job kinds:
    process     transcribe + summarize
    transcribe  audio -> transcript (resets speaker names)
    summarize   transcript -> summary (options: model, template)
"""

from __future__ import annotations

import json
import os
import socket
import threading
import time
import traceback
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable

from ..config import Settings
from ..storage.repository import Repository
from .process import JobCancelled, summarize_stage, transcribe_stage

KINDS = ("process", "transcribe", "summarize")
ACTIVE = ("queued", "running")
STALE_AFTER = timedelta(seconds=90)
HEARTBEAT_EVERY = 5.0


@dataclass
class Job:
    id: int
    meeting_id: str
    kind: str
    status: str
    options: dict
    progress: float
    message: str | None
    error: str | None
    created_at: str
    started_at: str | None
    finished_at: str | None

    @classmethod
    def from_row(cls, r) -> "Job":
        return cls(r["id"], r["meeting_id"], r["kind"], r["status"], json.loads(r["options"] or "{}"),
                   r["progress"], r["message"], r["error"], _utc_to_local(r["created_at"]), r["started_at"], r["finished_at"])


Listener = Callable[[Job], None]
# Runs one job; receives (job, status_fn, progress_fn, cancelled_fn).
Runner = Callable[[Job, Callable[[str], None], Callable[[float], None], Callable[[], bool]], None]


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _utc_to_local(stamp: str) -> str:
    """created_at is filled in by SQLite's datetime('now'), which is UTC; our other times are local."""
    utc = datetime.fromisoformat(stamp).replace(tzinfo=timezone.utc)
    return utc.astimezone().replace(tzinfo=None).isoformat(timespec="seconds")


class JobQueue:
    def __init__(self, settings: Settings, repo: Repository, runner: Runner | None = None):
        self.settings = settings
        self.repo = repo
        self.db = repo.db
        self.runner = runner or self._default_runner
        self.worker_id = f"{socket.gethostname()}:{os.getpid()}"
        self._listeners: list[Listener] = []
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ public API
    def add_listener(self, fn: Listener) -> None:
        """Called (from the worker thread) whenever a job changes. Qt UIs should re-emit as a signal."""
        self._listeners.append(fn)

    def submit(self, meeting_id: str, kind: str = "process", **options) -> Job:
        """Queue a job. Returns the already-active job instead if the same one is pending."""
        if kind not in KINDS:
            raise ValueError(f"Unknown job kind {kind!r}")
        with self.db.connect() as con:
            r = con.execute(
                "SELECT * FROM jobs WHERE meeting_id=? AND kind=? AND status IN ('queued','running') "
                "ORDER BY id DESC LIMIT 1", (meeting_id, kind),
            ).fetchone()
            if r is not None and json.loads(r["options"] or "{}") == options:
                return Job.from_row(r)
            cur = con.execute(
                "INSERT INTO jobs (meeting_id, kind, status, options, message) VALUES (?,?,?,?,?)",
                (meeting_id, kind, "queued", json.dumps(options, sort_keys=True), "Waiting"),
            )
            con.execute("UPDATE meetings SET status='queued' WHERE id=? AND status NOT IN "
                        "('transcribing','summarizing','recording')", (meeting_id,))
            job = Job.from_row(con.execute("SELECT * FROM jobs WHERE id=?", (cur.lastrowid,)).fetchone())
        self._notify(job)
        self._wake.set()
        return job

    def cancel(self, job_id: int) -> None:
        """Cancel a queued job now, or a running one at its next checkpoint."""
        with self.db.connect() as con:
            r = con.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            if r is None:
                raise KeyError(f"No job {job_id}")
            if r["status"] == "queued":
                con.execute("UPDATE jobs SET status='cancelled', finished_at=?, message='Cancelled' WHERE id=?",
                            (_now(), job_id))
                self._restore_meeting_status(con, r["meeting_id"])
            elif r["status"] == "running":
                # the worker (maybe in another process) polls this flag at its next checkpoint
                con.execute("UPDATE jobs SET cancel_requested=1, message='Cancelling' WHERE id=?", (job_id,))
            job = Job.from_row(con.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone())
        self._notify(job)

    def jobs(self, active_only: bool = False, meeting_id: str | None = None, limit: int = 100) -> list[Job]:
        sql, args = "SELECT * FROM jobs WHERE 1=1", []
        if active_only:
            sql += " AND status IN ('queued','running')"
        if meeting_id:
            sql += " AND meeting_id=?"
            args.append(meeting_id)
        sql += " ORDER BY id DESC LIMIT ?"
        args.append(limit)
        with self.db.connect() as con:
            return [Job.from_row(r) for r in con.execute(sql, args)]

    def get(self, job_id: int) -> Job:
        with self.db.connect() as con:
            return Job.from_row(con.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone())

    def start(self) -> None:
        """Run the worker in a background thread (desktop app)."""
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="job-worker", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join(timeout)

    def requeue_own(self) -> int:
        """Put this worker's running job back in the queue (app quitting mid-job), so it
        restarts right away next time instead of waiting for its heartbeat to go stale."""
        with self.db.connect() as con:
            return con.execute(
                "UPDATE jobs SET status='queued', message='Waiting (interrupted)', progress=0 "
                "WHERE status='running' AND worker=?", (self.worker_id,),
            ).rowcount

    def run_pending(self) -> int:
        """Process jobs in the calling thread until the queue is empty (CLI). Returns jobs run."""
        n = 0
        while (job := self._claim()) is not None:
            self._execute(job)
            n += 1
        return n

    # ------------------------------------------------------------------ worker
    def _loop(self) -> None:
        while not self._stop.is_set():
            job = self._claim()
            if job is None:
                self._wake.wait(timeout=2.0)
                self._wake.clear()
                continue
            self._execute(job)

    def _claim(self) -> Job | None:
        """Atomically take the oldest queued job (or a stale 'running' one left by a dead worker)."""
        stale = (datetime.now() - STALE_AFTER).isoformat(timespec="seconds")
        with self._lock, self.db.connect() as con:
            r = con.execute(
                """SELECT * FROM jobs WHERE status='queued'
                      OR (status='running' AND (heartbeat_at IS NULL OR heartbeat_at < ?))
                   ORDER BY id LIMIT 1""", (stale,),
            ).fetchone()
            if r is None:
                return None
            con.execute(
                """UPDATE jobs SET status='running', worker=?, started_at=?, heartbeat_at=?, progress=0,
                                  error=NULL, cancel_requested=0, message='Starting' WHERE id=?""",
                (self.worker_id, _now(), _now(), r["id"]),
            )
            return Job.from_row(con.execute("SELECT * FROM jobs WHERE id=?", (r["id"],)).fetchone())

    def _execute(self, job: Job) -> None:
        self._notify(job)
        last_beat = [0.0]

        def update(**fields) -> None:
            now = time.monotonic()
            if "progress" in fields and "message" not in fields and now - last_beat[0] < 0.5:
                return  # throttle progress writes
            last_beat[0] = now
            fields["heartbeat_at"] = _now()
            cols = ", ".join(f"{k}=?" for k in fields)
            with self.db.connect() as con:
                con.execute(f"UPDATE jobs SET {cols} WHERE id=?", (*fields.values(), job.id))
            for k, v in fields.items():
                if hasattr(job, k):
                    setattr(job, k, v)
            self._notify(job)

        def status(msg: str) -> None:
            update(message=msg)
            self._sync_meeting(job.meeting_id)

        def progress(f: float) -> None:
            update(progress=round(max(0.0, min(f, 1.0)), 3))

        last_check = [0.0, False]

        def cancelled() -> bool:
            now = time.monotonic()
            if not last_check[1] and now - last_check[0] > 1.0:
                last_check[0] = now
                with self.db.connect() as con:
                    r = con.execute("SELECT cancel_requested FROM jobs WHERE id=?", (job.id,)).fetchone()
                last_check[1] = bool(r and r["cancel_requested"])
            return last_check[1]

        try:
            self.runner(job, status, progress, cancelled)
            final = {"status": "done", "progress": 1.0, "message": "Done"}
        except JobCancelled:
            final = {"status": "cancelled", "message": "Cancelled"}
        except Exception as e:
            final = {"status": "failed", "message": "Failed", "error": f"{e}\n\n{traceback.format_exc(limit=5)}"}
        final["finished_at"] = _now()
        update(**final)
        self._sync_meeting(job.meeting_id)

    def _sync_meeting(self, meeting_id: str) -> None:
        folder = self.repo.folder(meeting_id)
        if folder.is_dir():
            self.repo.ingest(folder)

    def _restore_meeting_status(self, con, meeting_id: str) -> None:
        from .process import infer_status, read_meta

        folder = self.repo.folder(meeting_id)
        if folder.is_dir():
            con.execute("UPDATE meetings SET status=? WHERE id=?",
                        (read_meta(folder).get("status") or infer_status(folder), meeting_id))

    def _notify(self, job: Job) -> None:
        for fn in list(self._listeners):
            try:
                fn(job)
            except Exception:
                traceback.print_exc()

    # ------------------------------------------------------------------ default runner
    def _default_runner(self, job: Job, status, progress, cancelled) -> None:
        folder = self.repo.folder(job.meeting_id)
        if not folder.is_dir():
            raise FileNotFoundError(f"Meeting folder missing: {folder}")
        opts = job.options
        settings = self.settings.model_copy(deep=True)
        if opts.get("model"):
            settings.llm_model = opts["model"]
        if opts.get("template"):
            settings.prompt_template = opts["template"]

        if job.kind in ("process", "transcribe"):
            # transcription is ~90% of a 'process' job's progress bar
            scale = 0.9 if job.kind == "process" else 1.0
            transcribe_stage(folder, settings, status, lambda f: progress(f * scale),
                             diarize=opts.get("diarize"), num_speakers=opts.get("speakers"), cancelled=cancelled)
        if job.kind in ("process", "summarize"):
            summarize_stage(folder, settings, status, cancelled=cancelled)

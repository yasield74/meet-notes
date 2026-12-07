"""SQLite database: schema, migrations and connections.

The meeting folders stay the source of truth for audio and pipeline outputs
(transcript.json, summary.json, speakers.json). The database indexes them for
the library/search UI and stores state that only lives here: action-item
done flags and the job queue.
"""

from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

SCHEMA_VERSION = 3

SCHEMA = """
CREATE TABLE IF NOT EXISTS meetings (
    id            TEXT PRIMARY KEY,          -- folder name
    folder        TEXT NOT NULL,
    title         TEXT,
    started_at    TEXT,
    duration_sec  REAL,
    status        TEXT,                      -- recording|recorded|queued|transcribing|summarizing|ready|error
    error         TEXT,
    source_file   TEXT,
    whisper_model TEXT,
    llm_model     TEXT,
    tldr          TEXT,
    notes         TEXT NOT NULL DEFAULT '',
    updated_at    TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS meetings_started ON meetings(started_at DESC);

CREATE TABLE IF NOT EXISTS utterances (
    meeting_id TEXT NOT NULL REFERENCES meetings(id) ON DELETE CASCADE,
    idx        INTEGER NOT NULL,
    start      REAL NOT NULL,
    end        REAL NOT NULL,
    speaker    TEXT NOT NULL,                -- raw label, e.g. "Speaker 2"
    text       TEXT NOT NULL,
    PRIMARY KEY (meeting_id, idx)
);

CREATE VIRTUAL TABLE IF NOT EXISTS utterances_fts USING fts5(
    text, meeting_id UNINDEXED, idx UNINDEXED, tokenize = 'porter unicode61'
);

CREATE TABLE IF NOT EXISTS speakers (
    meeting_id TEXT NOT NULL REFERENCES meetings(id) ON DELETE CASCADE,
    label      TEXT NOT NULL,
    name       TEXT NOT NULL,
    PRIMARY KEY (meeting_id, label)
);

CREATE TABLE IF NOT EXISTS summaries (
    meeting_id TEXT PRIMARY KEY REFERENCES meetings(id) ON DELETE CASCADE,
    json       TEXT NOT NULL,
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS action_items (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,   -- never reused, so ids stay valid in UIs/CLI
    meeting_id TEXT NOT NULL REFERENCES meetings(id) ON DELETE CASCADE,
    position   INTEGER NOT NULL,
    task       TEXT NOT NULL,
    owner      TEXT,
    due        TEXT,
    priority   TEXT,
    timestamp  TEXT,
    done       INTEGER NOT NULL DEFAULT 0,
    done_at    TEXT
);
CREATE INDEX IF NOT EXISTS action_items_meeting ON action_items(meeting_id);

CREATE TABLE IF NOT EXISTS jobs (
    id           INTEGER PRIMARY KEY,
    meeting_id   TEXT NOT NULL,
    kind         TEXT NOT NULL,              -- process|transcribe|summarize
    status       TEXT NOT NULL,              -- queued|running|done|failed|cancelled
    options      TEXT NOT NULL DEFAULT '{}',
    progress     REAL NOT NULL DEFAULT 0,
    message      TEXT,
    error        TEXT,
    worker       TEXT,
    cancel_requested INTEGER NOT NULL DEFAULT 0,
    created_at   TEXT NOT NULL DEFAULT (datetime('now')),
    started_at   TEXT,
    finished_at  TEXT,
    heartbeat_at TEXT
);
CREATE INDEX IF NOT EXISTS jobs_status ON jobs(status, id);

-- "Ask your meetings": transcript passages and summaries with their embeddings
CREATE TABLE IF NOT EXISTS chunks (
    id         INTEGER PRIMARY KEY,
    meeting_id TEXT NOT NULL REFERENCES meetings(id) ON DELETE CASCADE,
    kind       TEXT NOT NULL,                -- transcript|summary
    start      REAL,
    end        REAL,
    text       TEXT NOT NULL,
    embedding  BLOB NOT NULL                 -- float32, L2-normalized
);
CREATE INDEX IF NOT EXISTS chunks_meeting ON chunks(meeting_id);

CREATE TABLE IF NOT EXISTS chunk_index (
    meeting_id TEXT PRIMARY KEY REFERENCES meetings(id) ON DELETE CASCADE,
    signature  TEXT NOT NULL,                -- changes when transcript, summary or speaker names change
    model      TEXT NOT NULL
);
"""


class Database:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        con = self._connection()
        version = con.execute("PRAGMA user_version").fetchone()[0]
        con.executescript(SCHEMA)  # executescript manages its own transaction
        if 0 < version < 2:
            self._migrate_v2(con)
        con.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    @staticmethod
    def _migrate_v2(con: sqlite3.Connection) -> None:
        """v1 -> v2: action_items ids become AUTOINCREMENT (keeps done flags)."""
        con.executescript(
            """
            BEGIN;
            ALTER TABLE action_items RENAME TO action_items_v1;
            CREATE TABLE action_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                meeting_id TEXT NOT NULL REFERENCES meetings(id) ON DELETE CASCADE,
                position INTEGER NOT NULL, task TEXT NOT NULL, owner TEXT, due TEXT, priority TEXT,
                timestamp TEXT, done INTEGER NOT NULL DEFAULT 0, done_at TEXT
            );
            INSERT INTO action_items SELECT * FROM action_items_v1;
            DROP TABLE action_items_v1;
            CREATE INDEX IF NOT EXISTS action_items_meeting ON action_items(meeting_id);
            COMMIT;
            """
        )

    def _connection(self) -> sqlite3.Connection:
        con = getattr(self._local, "con", None)
        if con is None:
            con = sqlite3.connect(self.path, timeout=30, isolation_level=None)  # autocommit; explicit BEGIN
            con.row_factory = sqlite3.Row
            con.execute("PRAGMA journal_mode = WAL")
            con.execute("PRAGMA foreign_keys = ON")
            con.execute("PRAGMA busy_timeout = 30000")
            self._local.con = con
        return con

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        """A per-thread connection inside a transaction."""
        con = self._connection()
        if con.in_transaction:  # nested use: join the outer transaction
            yield con
            return
        con.execute("BEGIN IMMEDIATE")
        try:
            yield con
            con.execute("COMMIT")
        except BaseException:
            if con.in_transaction:
                con.execute("ROLLBACK")
            raise

    def close(self) -> None:
        con = getattr(self._local, "con", None)
        if con is not None:
            con.close()
            self._local.con = None

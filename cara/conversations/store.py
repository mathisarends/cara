import asyncio
import sqlite3
import time
import uuid
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path

from harnessed.sessions import SessionCommit, StoredSession

_SCHEMA = """
CREATE TABLE IF NOT EXISTS conversations (
    session_id TEXT PRIMARY KEY,
    started_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS snapshots (
    session_id TEXT PRIMARY KEY,
    sequence INTEGER NOT NULL,
    document TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS journal (
    session_id TEXT NOT NULL,
    sequence INTEGER NOT NULL,
    document TEXT NOT NULL,
    PRIMARY KEY (session_id, sequence)
);
"""


class ConversationStore:
    """Persist Cara's sessions in one SQLite file so they survive restarts.

    Implements Harnessed's ``SessionStore``. Child sessions write through the
    same store, but only conversations Cara opened count as conversations.
    """

    def __init__(self, path: Path) -> None:
        self._path = path

    async def current_session_id(self) -> str:
        """Return the most recently started conversation, starting one if none exists."""
        return await asyncio.to_thread(self._current_session_id)

    async def read(self, session_id: str) -> StoredSession | None:
        return await asyncio.to_thread(self._read, session_id)

    async def write(self, commit: SessionCommit) -> None:
        await asyncio.to_thread(self._write, commit)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self._path)) as connection:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("PRAGMA synchronous=NORMAL")
            connection.executescript(_SCHEMA)
            with connection:
                yield connection

    def _current_session_id(self) -> str:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT session_id FROM conversations "
                "ORDER BY started_at DESC, rowid DESC LIMIT 1"
            ).fetchone()
            if row is not None:
                return row[0]
            session_id = str(uuid.uuid4())
            connection.execute(
                "INSERT INTO conversations (session_id, started_at) VALUES (?, ?)",
                (session_id, time.time()),
            )
            return session_id

    def _read(self, session_id: str) -> StoredSession | None:
        with self._connect() as connection:
            snapshot = connection.execute(
                "SELECT sequence, document FROM snapshots WHERE session_id = ?",
                (session_id,),
            ).fetchone()
            if snapshot is None:
                return None
            sequence, document = snapshot
            rows = connection.execute(
                "SELECT document FROM journal WHERE session_id = ? AND sequence >= ? "
                "ORDER BY sequence",
                (session_id, sequence),
            ).fetchall()
        journal = [row[0] for row in rows]
        return StoredSession(document, journal)

    def _write(self, commit: SessionCommit) -> None:
        entries = [
            (commit.session_id, entry.sequence, entry.to_json())
            for entry in commit.journal
        ]
        with self._connect() as connection:
            connection.executemany(
                "INSERT OR IGNORE INTO journal (session_id, sequence, document) "
                "VALUES (?, ?, ?)",
                entries,
            )
            snapshot = commit.snapshot
            if snapshot is not None:
                connection.execute(
                    "INSERT INTO snapshots (session_id, sequence, document) "
                    "VALUES (?, ?, ?) ON CONFLICT (session_id) DO UPDATE SET "
                    "sequence = excluded.sequence, document = excluded.document",
                    (commit.session_id, snapshot.sequence, snapshot.to_json()),
                )

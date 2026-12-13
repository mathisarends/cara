import asyncio
import re
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from types import TracebackType
from typing import Self

import aiosqlite
from harnessed.events import Message, Turn, TurnOutcome
from harnessed.models import InputOrigin
from harnessed.sessions import JournalEntry, SessionCommit, StoredSession

_SCHEMA = """
CREATE TABLE IF NOT EXISTS threads (
    session_id TEXT PRIMARY KEY,
    started_at REAL NOT NULL,
    last_active_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS snapshots (
    session_id TEXT PRIMARY KEY,
    sequence INTEGER NOT NULL,
    document TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS thread_scopes (
    session_id TEXT PRIMARY KEY REFERENCES threads(session_id),
    scope TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS journal (
    session_id TEXT NOT NULL,
    sequence INTEGER NOT NULL,
    document TEXT NOT NULL,
    PRIMARY KEY (session_id, sequence)
);
CREATE TABLE IF NOT EXISTS thread_turns (
    session_id TEXT NOT NULL,
    turn_id TEXT NOT NULL,
    first_sequence INTEGER NOT NULL,
    last_sequence INTEGER,
    completed_at REAL,
    PRIMARY KEY (session_id, turn_id)
);
CREATE INDEX IF NOT EXISTS completed_turns ON thread_turns(session_id, last_sequence)
    WHERE last_sequence IS NOT NULL;
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY,
    session_id TEXT NOT NULL,
    sequence INTEGER NOT NULL,
    role TEXT NOT NULL,
    text TEXT NOT NULL,
    created_at REAL NOT NULL,
    UNIQUE (session_id, sequence)
);
CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(
    text,
    content = 'messages',
    content_rowid = 'id',
    tokenize = 'trigram remove_diacritics 1'
);
CREATE TRIGGER IF NOT EXISTS messages_indexed AFTER INSERT ON messages BEGIN
    INSERT INTO messages_fts (rowid, text) VALUES (new.id, new.text);
END;
"""

# The trigram tokenizer cannot match shorter terms.
_MIN_TERM_LENGTH = 3


class MessageRole(StrEnum):
    USER = "user"
    ASSISTANT = "assistant"


@dataclass(frozen=True, slots=True)
class StoredThread:
    thread_id: str
    started_at: datetime
    last_active_at: datetime
    message_count: int
    opening_message: str | None


@dataclass(frozen=True, slots=True)
class StoredMessage:
    thread_id: str
    role: MessageRole
    text: str
    said_at: datetime


@dataclass(frozen=True, slots=True)
class CompletedThread:
    thread_id: str
    through: int
    completed_at: float


class ThreadStore:
    """Persist Cara's threads in SQLite and index their messages for search.

    Implements Harnessed's ``SessionStore``. Child sessions write through the
    same store, but only sessions started with ``start_thread`` count as
    threads. Enter the store before use; it holds one connection.
    """

    def __init__(self, path: Path) -> None:
        self._path = path
        self._connection: aiosqlite.Connection | None = None
        self._write_lock = asyncio.Lock()
        self._active_threads: dict[str, str] = {}
        self._turn_activity = asyncio.Event()

    async def __aenter__(self) -> Self:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        connection = await aiosqlite.connect(self._path)
        try:
            await connection.execute("PRAGMA journal_mode=WAL")
            await connection.execute("PRAGMA synchronous=NORMAL")
            await connection.executescript(_SCHEMA)
            await connection.commit()
        except BaseException:
            await connection.close()
            raise
        self._active_threads.clear()
        self._connection = connection
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        connection = self._connection
        self._connection = None
        if connection is not None:
            await connection.close()

    async def start_thread(self, *, scope: str | None = None) -> str:
        """Start a thread that becomes the latest one, and return its ID."""
        connection = self._require_connection()
        thread_id = str(uuid.uuid4())
        now = time.time()
        async with self._write_lock:
            try:
                await connection.execute(
                    "INSERT INTO threads (session_id, started_at, last_active_at) "
                    "VALUES (?, ?, ?)",
                    (thread_id, now, now),
                )
                if scope is not None:
                    await connection.execute(
                        "INSERT INTO thread_scopes VALUES (?, ?)", (thread_id, scope)
                    )
                await connection.commit()
            except BaseException:
                await connection.rollback()
                raise
        return thread_id

    async def latest_thread(self, *, scope: str | None = None) -> StoredThread | None:
        """Return the most recently started thread, if there is one."""
        threads = await self._threads(
            "LEFT JOIN thread_scopes s ON s.session_id = t.session_id "
            "WHERE s.scope IS ? ORDER BY t.started_at DESC, t.rowid DESC LIMIT 1",
            (scope,),
        )
        return threads[0] if threads else None

    async def thread(self, thread_id: str) -> StoredThread | None:
        threads = await self._threads("WHERE t.session_id = ?", (thread_id,))
        return threads[0] if threads else None

    async def recent_threads(self, limit: int) -> list[StoredThread]:
        """List threads with messages, most recently active first."""
        return await self._threads(
            "WHERE EXISTS (SELECT 1 FROM messages m WHERE m.session_id = t.session_id) "
            "ORDER BY t.last_active_at DESC LIMIT ?",
            (limit,),
        )

    async def messages(
        self, thread_id: str, *, offset: int, limit: int
    ) -> list[StoredMessage]:
        """Return a thread's messages in the order they were said."""
        connection = self._require_connection()
        rows = await connection.execute_fetchall(
            "SELECT session_id, role, text, created_at FROM messages "
            "WHERE session_id = ? ORDER BY sequence LIMIT ? OFFSET ?",
            (thread_id, limit, offset),
        )
        return [_message(*row) for row in rows]

    async def user_messages_between(
        self, after: datetime, until: datetime
    ) -> list[StoredMessage]:
        """Return what the user said in threads after ``after`` up to ``until``.

        Messages come oldest first and are dated by when they were stored.
        """
        connection = self._require_connection()
        rows = await connection.execute_fetchall(
            "SELECT m.session_id, m.role, m.text, m.created_at FROM messages m "
            "JOIN threads t ON t.session_id = m.session_id "
            "WHERE m.role = 'user' AND m.created_at > ? AND m.created_at <= ? "
            "ORDER BY m.created_at, m.id",
            (after.timestamp(), until.timestamp()),
        )
        return [_message(*row) for row in rows]

    async def search(self, query: str, *, limit: int) -> list[StoredMessage]:
        """Find thread messages that contain any of the query's words.

        Words match inside longer words, so "lampe" finds "Schreibtischlampe".
        Words shorter than three characters are ignored.
        """
        expression = _match_expression(query)
        if expression is None:
            return []
        connection = self._require_connection()
        rows = await connection.execute_fetchall(
            "SELECT m.session_id, m.role, m.text, m.created_at "
            "FROM messages_fts "
            "JOIN messages m ON m.id = messages_fts.rowid "
            "JOIN threads t ON t.session_id = m.session_id "
            "WHERE messages_fts MATCH ? "
            "ORDER BY messages_fts.rank LIMIT ?",
            (expression, limit),
        )
        return [_message(*row) for row in rows]

    @property
    def turn_activity(self) -> asyncio.Event:
        """A one-shot signal for the next committed turn start or end."""
        return self._turn_activity

    async def idle_threads(self) -> list[CompletedThread]:
        """Last completed boundary for each idle top-level thread."""
        connection = self._require_connection()
        async with self._write_lock:
            rows = await connection.execute_fetchall(
                "SELECT session_id, MAX(last_sequence), MAX(completed_at) FROM thread_turns "
                "JOIN threads USING (session_id) WHERE last_sequence IS NOT NULL GROUP BY session_id"
            )
        return [
            CompletedThread(*row) for row in rows if row[0] not in self._active_threads
        ]

    async def turn_evidence(
        self, thread_id: str, *, after: int, through: int
    ) -> list[JournalEntry]:
        """Return dialogue and tool results from completed turns within fixed boundaries."""
        connection = self._require_connection()
        rows = await connection.execute_fetchall(
            "SELECT j.document FROM thread_turns t JOIN journal j "
            "ON j.session_id = t.session_id AND j.sequence BETWEEN t.first_sequence AND t.last_sequence "
            "WHERE t.session_id = ? AND t.last_sequence > ? AND t.last_sequence <= ? "
            "AND json_extract(j.document, '$.record.type') IN "
            "('turn.started', 'user.message', 'assistant.message', 'tool.call.finished') "
            "ORDER BY j.sequence",
            (thread_id, after, through),
        )
        return [JournalEntry.from_json(row[0]) for row in rows]

    async def read(self, session_id: str) -> StoredSession | None:
        connection = self._require_connection()
        cursor = await connection.execute(
            "SELECT sequence, document FROM snapshots WHERE session_id = ?",
            (session_id,),
        )
        snapshot = await cursor.fetchone()
        await cursor.close()
        if snapshot is None:
            return None
        sequence, document = snapshot
        rows = await connection.execute_fetchall(
            "SELECT document FROM journal WHERE session_id = ? AND sequence >= ? "
            "ORDER BY sequence",
            (session_id, sequence),
        )
        journal = [row[0] for row in rows]
        return StoredSession(document, journal)

    async def write(self, commit: SessionCommit) -> None:
        connection = self._require_connection()
        now = time.time()
        session_id = commit.session_id
        entries = [
            (session_id, entry.sequence, entry.to_json()) for entry in commit.journal
        ]
        messages = [
            (session_id, message.sequence, message.role, message.text, now)
            for message in _spoken_messages(commit)
        ]
        async with self._write_lock:
            try:
                await connection.executemany(
                    "INSERT OR IGNORE INTO journal (session_id, sequence, document) "
                    "VALUES (?, ?, ?)",
                    entries,
                )
                active_turn = self._active_threads.get(session_id)
                turn_boundaries = [
                    entry
                    for entry in commit.journal
                    if isinstance(entry.record, Turn.StartedEvent | Turn.EndedEvent)
                ]
                for entry in turn_boundaries:
                    match entry.record:
                        case Turn.StartedEvent(turn_id=turn_id):
                            cursor = await connection.execute(
                                "INSERT OR IGNORE INTO thread_turns(session_id, turn_id, first_sequence) "
                                "VALUES (?, ?, ?)",
                                (session_id, turn_id, entry.sequence),
                            )
                            if cursor.rowcount:
                                active_turn = turn_id
                            await cursor.close()
                        case Turn.EndedEvent(
                            turn_id=turn_id, reason=TurnOutcome.COMPLETED
                        ):
                            await connection.execute(
                                "UPDATE thread_turns SET last_sequence = ?, completed_at = ? "
                                "WHERE session_id = ? AND turn_id = ? AND last_sequence IS NULL",
                                (entry.sequence, now, session_id, turn_id),
                            )
                    if (
                        isinstance(entry.record, Turn.EndedEvent)
                        and active_turn == entry.record.turn_id
                    ):
                        active_turn = None
                snapshot = commit.snapshot
                if snapshot is not None:
                    await connection.execute(
                        "INSERT INTO snapshots (session_id, sequence, document) "
                        "VALUES (?, ?, ?) ON CONFLICT (session_id) DO UPDATE SET "
                        "sequence = excluded.sequence, document = excluded.document",
                        (session_id, snapshot.sequence, snapshot.to_json()),
                    )
                await connection.executemany(
                    "INSERT OR IGNORE INTO messages "
                    "(session_id, sequence, role, text, created_at) "
                    "VALUES (?, ?, ?, ?, ?)",
                    messages,
                )
                await connection.execute(
                    "UPDATE threads SET last_active_at = ? WHERE session_id = ?",
                    (now, session_id),
                )
                await connection.commit()
            except BaseException:
                await connection.rollback()
                raise

            if turn_boundaries:
                if active_turn is None:
                    self._active_threads.pop(session_id, None)
                else:
                    self._active_threads[session_id] = active_turn
                self._turn_activity.set()
                self._turn_activity = asyncio.Event()

    async def _threads(
        self, clause: str, parameters: tuple[object, ...]
    ) -> list[StoredThread]:
        connection = self._require_connection()
        rows = await connection.execute_fetchall(
            "SELECT t.session_id, t.started_at, t.last_active_at, "
            "(SELECT COUNT(*) FROM messages m WHERE m.session_id = t.session_id), "
            "(SELECT m.text FROM messages m WHERE m.session_id = t.session_id "
            f"AND m.role = 'user' ORDER BY m.sequence LIMIT 1) FROM threads t {clause}",
            parameters,
        )
        return [
            StoredThread(
                thread_id=thread_id,
                started_at=_local_time(started_at),
                last_active_at=_local_time(last_active_at),
                message_count=message_count,
                opening_message=opening_message,
            )
            for thread_id, started_at, last_active_at, message_count, opening_message in rows
        ]

    def _require_connection(self) -> aiosqlite.Connection:
        if self._connection is None:
            raise RuntimeError("Enter the ThreadStore before using it")
        return self._connection


@dataclass(frozen=True, slots=True)
class _SpokenMessage:
    sequence: int
    role: MessageRole
    text: str


def _spoken_messages(commit: SessionCommit) -> Iterator[_SpokenMessage]:
    for entry in commit.journal:
        match entry.record:
            case Message.UserEvent(message=message) if (
                message.origin is InputOrigin.USER
            ):
                role = MessageRole.USER
            case Message.AssistantEvent(message=message):
                role = MessageRole.ASSISTANT
            case _:
                continue
        text = message.text.strip()
        if text:
            yield _SpokenMessage(entry.sequence, role, text)


def _match_expression(query: str) -> str | None:
    words = [
        word for word in re.findall(r"\w+", query) if len(word) >= _MIN_TERM_LENGTH
    ]
    if not words:
        return None
    return " OR ".join(f'"{word}"' for word in words)


def _message(thread_id: str, role: str, text: str, created_at: float) -> StoredMessage:
    return StoredMessage(
        thread_id=thread_id,
        role=MessageRole(role),
        text=text,
        said_at=_local_time(created_at),
    )


def _local_time(timestamp: float) -> datetime:
    return datetime.fromtimestamp(timestamp).astimezone()

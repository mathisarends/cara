import asyncio
import re
import time
import uuid
from collections.abc import AsyncGenerator, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from types import TracebackType
from typing import Self

import aiosqlite
from harnessed import Agent, Session, SessionStatus
from harnessed.events import TurnEndedEvent, TurnOutcome, TurnStartedEvent
from harnessed.models import AssistantMessage, InputOrigin, UserMessage
from harnessed.sessions import HistoryEntry, SessionCommit, StoredSession
from harnessed.sessions import StoredMessage as SessionMessage

CONVERSATIONS_DATABASE = "conversations.sqlite3"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS threads (
    session_id TEXT PRIMARY KEY,
    scope TEXT,
    started_at REAL NOT NULL,
    last_active_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS session_checkpoints (
    session_id TEXT PRIMARY KEY,
    document TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS session_messages (
    session_id TEXT NOT NULL,
    position INTEGER NOT NULL,
    turn_id TEXT,
    document TEXT NOT NULL,
    PRIMARY KEY (session_id, position)
);
CREATE TABLE IF NOT EXISTS completed_turns (
    session_id TEXT NOT NULL,
    turn_id TEXT NOT NULL,
    boundary INTEGER NOT NULL,
    completed_at REAL NOT NULL,
    PRIMARY KEY (session_id, turn_id)
);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY,
    session_id TEXT NOT NULL,
    position INTEGER NOT NULL,
    role TEXT NOT NULL,
    text TEXT NOT NULL,
    created_at REAL NOT NULL,
    UNIQUE (session_id, position)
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
        self._active_threads: set[str] = set()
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
                    "INSERT INTO threads (session_id, scope, started_at, last_active_at) "
                    "VALUES (?, ?, ?, ?)",
                    (thread_id, scope, now, now),
                )
                await connection.commit()
            except BaseException:
                await connection.rollback()
                raise
        return thread_id

    async def latest_thread(self, *, scope: str | None = None) -> StoredThread | None:
        """Return the most recently started thread, if there is one."""
        threads = await self._threads(
            "WHERE t.scope IS ? ORDER BY t.started_at DESC, t.rowid DESC LIMIT 1",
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
            "WHERE session_id = ? ORDER BY position LIMIT ? OFFSET ?",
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
                "SELECT session_id, MAX(boundary), MAX(completed_at) FROM completed_turns "
                "JOIN threads USING (session_id) GROUP BY session_id"
            )
        return [
            CompletedThread(*row) for row in rows if row[0] not in self._active_threads
        ]

    async def turn_evidence(
        self, thread_id: str, *, after: int, through: int
    ) -> list[HistoryEntry]:
        """Messages in completed turns between two fixed review boundaries."""
        connection = self._require_connection()
        # Reviews need the messages but never the attached images or spilled files.
        rows = await connection.execute_fetchall(
            "SELECT json_remove(m.document, '$.assets', '$.files') "
            "FROM session_messages m JOIN completed_turns t USING (session_id, turn_id) "
            "WHERE m.session_id = ? AND m.position >= ? AND m.position < ? "
            "AND t.boundary <= ? ORDER BY m.position",
            (thread_id, after, through, through),
        )
        return [SessionMessage.from_json(row[0]) for row in rows]

    @asynccontextmanager
    async def session(self, agent: Agent, session_id: str) -> AsyncGenerator[Session]:
        """Continue a conversation for a fresh request after a restart."""
        async with agent.session(id=session_id, store=self) as session:
            # A new request supersedes interrupted work.
            # In particular, never replay a tentative command after a crash.
            if session.status is SessionStatus.PAUSED:
                await session.abort()
            yield session

    async def read(self, session_id: str) -> StoredSession | None:
        connection = self._require_connection()
        async with self._write_lock:
            async with connection.execute(
                "SELECT document FROM session_checkpoints WHERE session_id = ?",
                (session_id,),
            ) as cursor:
                checkpoint = await cursor.fetchone()
            if checkpoint is None:
                return None
            rows = await connection.execute_fetchall(
                "SELECT document FROM session_messages WHERE session_id = ? "
                "ORDER BY position",
                (session_id,),
            )
        documents = [row[0] for row in rows]
        return StoredSession(documents, checkpoint[0])

    async def write(self, commit: SessionCommit) -> None:
        connection = self._require_connection()
        now = time.time()
        session_id = commit.session_id
        documents = [
            (session_id, entry.position, entry.turn_id, entry.to_json())
            for entry in commit.messages
        ]
        checkpoint = commit.checkpoint.to_json()
        messages = [
            (session_id, message.position, message.role, message.text, now)
            for message in _spoken_messages(commit)
        ]
        boundaries = [
            event
            for event in commit.events
            if isinstance(event, TurnStartedEvent | TurnEndedEvent)
        ]
        completed = [
            (session_id, event.turn_id, commit.checkpoint.next_position, now)
            for event in boundaries
            if isinstance(event, TurnEndedEvent)
            and event.reason is TurnOutcome.COMPLETED
        ]
        async with self._write_lock:
            try:
                if documents:
                    await connection.executemany(
                        "INSERT INTO session_messages VALUES (?, ?, ?, ?)", documents
                    )
                await connection.execute(
                    "INSERT INTO session_checkpoints VALUES (?, ?) "
                    "ON CONFLICT (session_id) DO UPDATE SET document = excluded.document",
                    (session_id, checkpoint),
                )
                if messages:
                    await connection.executemany(
                        "INSERT INTO messages (session_id, position, role, text, created_at) "
                        "VALUES (?, ?, ?, ?, ?)",
                        messages,
                    )
                if completed:
                    await connection.executemany(
                        "INSERT INTO completed_turns VALUES (?, ?, ?, ?)", completed
                    )
                await connection.execute(
                    "UPDATE threads SET last_active_at = ? WHERE session_id = ?",
                    (now, session_id),
                )
                await connection.commit()
            except BaseException:
                await connection.rollback()
                raise

            if boundaries:
                if commit.checkpoint.turn is None:
                    self._active_threads.discard(session_id)
                else:
                    self._active_threads.add(session_id)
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
            f"AND m.role = 'user' ORDER BY m.position LIMIT 1) FROM threads t {clause}",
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
    position: int
    role: MessageRole
    text: str


def _spoken_messages(commit: SessionCommit) -> Iterator[_SpokenMessage]:
    for entry in commit.messages:
        if entry.observation is not None:
            continue
        match entry.message:
            case UserMessage(origin=InputOrigin.USER):
                role = MessageRole.USER
            case AssistantMessage():
                role = MessageRole.ASSISTANT
            case _:
                continue
        text = entry.message.text.strip()
        if text:
            yield _SpokenMessage(entry.position, role, text)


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

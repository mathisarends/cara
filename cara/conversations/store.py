import asyncio
import re
import time
import uuid
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from types import TracebackType
from typing import Self

import aiosqlite
from harnessed.events import TurnEndedEvent, TurnOutcome, TurnStartedEvent
from harnessed.sessions import (
    HistoryEntry,
    SessionCommit,
    StoredMessage as SessionMessage,
    StoredSession,
)

CONVERSATIONS_DATABASE = "conversations.sqlite3"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS conversations (
    session_id TEXT PRIMARY KEY,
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
CREATE TABLE IF NOT EXISTS recent_dialogue (
    user_id INTEGER PRIMARY KEY,
    reply_id INTEGER,
    room_id TEXT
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

_TRIGRAM_LENGTH = 3


class MessageRole(StrEnum):
    USER = "user"
    ASSISTANT = "assistant"


@dataclass(frozen=True, slots=True)
class StoredConversation:
    conversation_id: str
    started_at: datetime
    last_active_at: datetime
    message_count: int
    opening_message: str | None


@dataclass(frozen=True, slots=True)
class StoredMessage:
    conversation_id: str
    role: MessageRole
    text: str
    said_at: datetime


@dataclass(frozen=True, slots=True)
class CompletedConversation:
    conversation_id: str
    through: int
    completed_at: float


@dataclass(frozen=True, slots=True)
class Exchange:
    user: str
    reply: str
    room_id: str | None
    ended_at: datetime

    @property
    def utterance(self) -> str:
        room = f", {self.room_id}" if self.room_id else ""
        return f"[{self.ended_at:%Y-%m-%d %H:%M:%S}{room}] User: {self.user}"


class ConversationStore:
    def __init__(self, path: Path) -> None:
        self._path = path
        self._connection: aiosqlite.Connection | None = None
        self._write_lock = asyncio.Lock()
        self._context_revision = 0
        self._active_conversations: set[str] = set()
        self._turn_activity = asyncio.Event()

    async def __aenter__(self) -> Self:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        connection = await aiosqlite.connect(self._path)
        try:
            await connection.execute("PRAGMA journal_mode=WAL")
            await connection.execute("PRAGMA synchronous=NORMAL")
            legacy = await connection.execute_fetchall(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='threads'"
            )
            if any(legacy):
                await connection.execute("ALTER TABLE threads RENAME TO conversations")
            await connection.executescript(_SCHEMA)
            await connection.commit()
        except BaseException:
            await connection.close()
            raise
        self._active_conversations.clear()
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

    @asynccontextmanager
    async def _transaction(self) -> AsyncGenerator[aiosqlite.Connection]:
        connection = self._require_connection()
        async with self._write_lock:
            try:
                yield connection
                await connection.commit()
            except BaseException:
                await connection.rollback()
                raise

    async def start_conversation(self) -> str:
        conversation_id = str(uuid.uuid4())
        now = time.time()
        async with self._transaction() as connection:
            await connection.execute(
                "INSERT INTO conversations (session_id, started_at, last_active_at) "
                "VALUES (?, ?, ?)",
                (conversation_id, now, now),
            )
        return conversation_id

    @property
    def context_revision(self) -> int:
        return self._context_revision

    async def reset_context(self) -> None:
        async with self._transaction() as connection:
            await connection.execute("DELETE FROM recent_dialogue")
            self._context_revision += 1

    async def record_exchange(
        self,
        conversation_id: str,
        exchange: Exchange,
        *,
        context_revision: int,
        limit: int,
    ) -> None:
        ended_at = exchange.ended_at.timestamp()
        async with self._transaction() as connection:

            async def append(role: MessageRole, text: str) -> int | None:
                if not text:
                    return None
                cursor = await connection.execute(
                    "INSERT INTO messages "
                    "(session_id, position, role, text, created_at) "
                    "SELECT ?, COALESCE(MAX(position), -1) + 1, ?, ?, ? "
                    "FROM messages WHERE session_id = ?",
                    (conversation_id, role, text, ended_at, conversation_id),
                )
                return cursor.lastrowid

            user_id = await append(MessageRole.USER, exchange.user)
            reply_id = await append(MessageRole.ASSISTANT, exchange.reply)
            await connection.execute(
                "UPDATE conversations SET last_active_at = ? WHERE session_id = ?",
                (ended_at, conversation_id),
            )
            if user_id is not None and context_revision == self._context_revision:
                await connection.execute(
                    "INSERT INTO recent_dialogue VALUES (?, ?, ?)",
                    (user_id, reply_id, exchange.room_id),
                )
                await connection.execute(
                    "DELETE FROM recent_dialogue WHERE user_id < ("
                    "SELECT user_id FROM recent_dialogue ORDER BY user_id DESC "
                    "LIMIT 1 OFFSET ?)",
                    (limit - 1,),
                )

    async def recent_dialogue(self, limit: int) -> tuple[Exchange, ...]:
        connection = self._require_connection()
        rows = await connection.execute_fetchall(
            "SELECT u.text, a.text, d.room_id, u.created_at FROM recent_dialogue d "
            "JOIN messages u ON u.id = d.user_id "
            "LEFT JOIN messages a ON a.id = d.reply_id "
            "ORDER BY d.user_id DESC LIMIT ?",
            (limit,),
        )
        return tuple(
            Exchange(user, reply or "", room, _local_time(ended_at))
            for user, reply, room, ended_at in reversed(list(rows))
        )

    async def conversation(self, conversation_id: str) -> StoredConversation | None:
        conversations = await self._conversations(
            "WHERE t.session_id = ?", (conversation_id,)
        )
        return conversations[0] if conversations else None

    async def recent_conversations(self, limit: int) -> list[StoredConversation]:
        return await self._conversations(
            "WHERE EXISTS (SELECT 1 FROM messages m WHERE m.session_id = t.session_id) "
            "ORDER BY t.last_active_at DESC, t.rowid DESC LIMIT ?",
            (limit,),
        )

    async def messages(
        self, conversation_id: str, *, offset: int, limit: int
    ) -> list[StoredMessage]:
        connection = self._require_connection()
        rows = await connection.execute_fetchall(
            "SELECT session_id, role, text, created_at FROM messages "
            "WHERE session_id = ? ORDER BY position LIMIT ? OFFSET ?",
            (conversation_id, limit, offset),
        )
        return [_message(row) for row in rows]

    async def user_messages_between(
        self, after: datetime, until: datetime
    ) -> list[StoredMessage]:
        connection = self._require_connection()
        rows = await connection.execute_fetchall(
            "SELECT m.session_id, m.role, m.text, m.created_at FROM messages m "
            "JOIN conversations t ON t.session_id = m.session_id "
            "WHERE m.role = 'user' AND m.created_at > ? AND m.created_at <= ? "
            "ORDER BY m.created_at, m.id",
            (after.timestamp(), until.timestamp()),
        )
        return [_message(row) for row in rows]

    async def search(self, query: str, *, limit: int) -> list[StoredMessage]:
        expression = _match_expression(query)
        if expression is None:
            return []
        connection = self._require_connection()
        rows = await connection.execute_fetchall(
            "SELECT m.session_id, m.role, m.text, m.created_at "
            "FROM messages_fts "
            "JOIN messages m ON m.id = messages_fts.rowid "
            "JOIN conversations t ON t.session_id = m.session_id "
            "WHERE messages_fts MATCH ? "
            "ORDER BY messages_fts.rank LIMIT ?",
            (expression, limit),
        )
        return [_message(row) for row in rows]

    @property
    def turn_activity(self) -> asyncio.Event:
        return self._turn_activity

    async def idle_conversations(self) -> list[CompletedConversation]:
        connection = self._require_connection()
        async with self._write_lock:
            rows = await connection.execute_fetchall(
                "SELECT session_id, MAX(boundary), MAX(completed_at) FROM "
                "completed_turns "
                "JOIN conversations USING (session_id) GROUP BY session_id"
            )
        return [
            CompletedConversation(*row)
            for row in rows
            if row[0] not in self._active_conversations
        ]

    async def turn_evidence(
        self, conversation_id: str, *, after: int, through: int
    ) -> list[HistoryEntry]:
        connection = self._require_connection()
        rows = await connection.execute_fetchall(
            "SELECT json_remove(m.document, '$.assets', '$.files') "
            "FROM session_messages m JOIN completed_turns t USING "
            "(session_id, turn_id) "
            "WHERE m.session_id = ? AND m.position >= ? AND m.position < ? "
            "AND t.boundary <= ? ORDER BY m.position",
            (conversation_id, after, through, through),
        )
        return [SessionMessage.from_json(row[0]) for row in rows]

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
                    "ON CONFLICT (session_id) DO UPDATE SET document = "
                    "excluded.document",
                    (session_id, checkpoint),
                )
                if completed:
                    await connection.executemany(
                        "INSERT INTO completed_turns VALUES (?, ?, ?, ?)", completed
                    )
                await connection.commit()
            except BaseException:
                await connection.rollback()
                raise

            if boundaries:
                if commit.checkpoint.turn is None:
                    self._active_conversations.discard(session_id)
                else:
                    self._active_conversations.add(session_id)
                self._turn_activity.set()
                self._turn_activity = asyncio.Event()

    async def _conversations(
        self, clause: str, parameters: tuple[object, ...]
    ) -> list[StoredConversation]:
        connection = self._require_connection()
        rows = await connection.execute_fetchall(
            "SELECT t.session_id, t.started_at, t.last_active_at, "
            "(SELECT COUNT(*) FROM messages m WHERE m.session_id = t.session_id), "
            "(SELECT m.text FROM messages m WHERE m.session_id = t.session_id "
            "AND m.role = 'user' ORDER BY m.position LIMIT 1) "
            f"FROM conversations t {clause}",
            parameters,
        )
        return [
            StoredConversation(
                conversation_id=conversation_id,
                started_at=_local_time(started_at),
                last_active_at=_local_time(last_active_at),
                message_count=count,
                opening_message=opening,
            )
            for conversation_id, started_at, last_active_at, count, opening in rows
        ]

    def _require_connection(self) -> aiosqlite.Connection:
        if self._connection is None:
            raise RuntimeError("Enter the ConversationStore before using it")
        return self._connection


def _match_expression(query: str) -> str | None:
    words = [word for word in re.findall(r"\w+", query) if len(word) >= _TRIGRAM_LENGTH]
    if not words:
        return None
    return " OR ".join(f'"{word}"' for word in words)


def _message(row: aiosqlite.Row) -> StoredMessage:
    conversation_id, role, text, created_at = row
    return StoredMessage(
        conversation_id=conversation_id,
        role=MessageRole(role),
        text=text,
        said_at=_local_time(created_at),
    )


def _local_time(timestamp: float) -> datetime:
    return datetime.fromtimestamp(timestamp).astimezone()

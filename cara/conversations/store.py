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
from harnessed.events import AssistantMessageEvent, UserMessageEvent
from harnessed.sessions import SessionCommit, StoredSession

_SCHEMA = """
CREATE TABLE IF NOT EXISTS conversations (
    session_id TEXT PRIMARY KEY,
    started_at REAL NOT NULL,
    last_active_at REAL NOT NULL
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


class ConversationStore:
    """Persist Cara's sessions in SQLite and index their messages for search.

    Implements Harnessed's ``SessionStore``. Child sessions write through the
    same store, but only sessions started with ``start_conversation`` count as
    conversations. Enter the store before use; it holds one connection.
    """

    def __init__(self, path: Path) -> None:
        self._path = path
        self._connection: aiosqlite.Connection | None = None
        self._write_lock = asyncio.Lock()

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

    async def start_conversation(self) -> str:
        """Start a conversation that becomes the latest one, and return its ID."""
        connection = self._require_connection()
        conversation_id = str(uuid.uuid4())
        now = time.time()
        async with self._write_lock:
            await connection.execute(
                "INSERT INTO conversations (session_id, started_at, last_active_at) "
                "VALUES (?, ?, ?)",
                (conversation_id, now, now),
            )
            await connection.commit()
        return conversation_id

    async def latest_conversation(self) -> StoredConversation | None:
        """Return the most recently started conversation, if there is one."""
        conversations = await self._conversations(
            "ORDER BY c.started_at DESC, c.rowid DESC LIMIT 1", ()
        )
        return conversations[0] if conversations else None

    async def conversation(self, conversation_id: str) -> StoredConversation | None:
        conversations = await self._conversations(
            "WHERE c.session_id = ?", (conversation_id,)
        )
        return conversations[0] if conversations else None

    async def recent_conversations(self, limit: int) -> list[StoredConversation]:
        """List conversations with messages, most recently active first."""
        return await self._conversations(
            "WHERE EXISTS (SELECT 1 FROM messages m WHERE m.session_id = c.session_id) "
            "ORDER BY c.last_active_at DESC LIMIT ?",
            (limit,),
        )

    async def messages(
        self, conversation_id: str, *, offset: int, limit: int
    ) -> list[StoredMessage]:
        """Return a conversation's messages in the order they were said."""
        connection = self._require_connection()
        rows = await connection.execute_fetchall(
            "SELECT session_id, role, text, created_at FROM messages "
            "WHERE session_id = ? ORDER BY sequence LIMIT ? OFFSET ?",
            (conversation_id, limit, offset),
        )
        return [_message(row) for row in rows]

    async def search(self, query: str, *, limit: int) -> list[StoredMessage]:
        """Find conversation messages that contain any of the query's words.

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
            "JOIN conversations c ON c.session_id = m.session_id "
            "WHERE messages_fts MATCH ? "
            "ORDER BY messages_fts.rank LIMIT ?",
            (expression, limit),
        )
        return [_message(row) for row in rows]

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
            (session_id, sequence, role, text, now)
            for sequence, role, text in _spoken_messages(commit)
        ]
        async with self._write_lock:
            try:
                await connection.executemany(
                    "INSERT OR IGNORE INTO journal (session_id, sequence, document) "
                    "VALUES (?, ?, ?)",
                    entries,
                )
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
                    "UPDATE conversations SET last_active_at = ? WHERE session_id = ?",
                    (now, session_id),
                )
                await connection.commit()
            except BaseException:
                await connection.rollback()
                raise

    async def _conversations(
        self, clause: str, parameters: tuple[object, ...]
    ) -> list[StoredConversation]:
        connection = self._require_connection()
        rows = await connection.execute_fetchall(
            "SELECT c.session_id, c.started_at, c.last_active_at, "
            "(SELECT COUNT(*) FROM messages m WHERE m.session_id = c.session_id), "
            "(SELECT m.text FROM messages m WHERE m.session_id = c.session_id "
            f"AND m.role = 'user' ORDER BY m.sequence LIMIT 1) FROM conversations c {clause}",
            parameters,
        )
        return [
            StoredConversation(
                conversation_id=conversation_id,
                started_at=_local_time(started_at),
                last_active_at=_local_time(last_active_at),
                message_count=message_count,
                opening_message=opening_message,
            )
            for conversation_id, started_at, last_active_at, message_count, opening_message in rows
        ]

    def _require_connection(self) -> aiosqlite.Connection:
        if self._connection is None:
            raise RuntimeError("Enter the ConversationStore before using it")
        return self._connection


def _spoken_messages(commit: SessionCommit) -> Iterator[tuple[int, MessageRole, str]]:
    for entry in commit.journal:
        match entry.record:
            case UserMessageEvent(message=message):
                role = MessageRole.USER
            case AssistantMessageEvent(message=message):
                role = MessageRole.ASSISTANT
            case _:
                continue
        text = message.text.strip()
        if text:
            yield entry.sequence, role, text


def _match_expression(query: str) -> str | None:
    words = [
        word for word in re.findall(r"\w+", query) if len(word) >= _MIN_TERM_LENGTH
    ]
    if not words:
        return None
    return " OR ".join(f'"{word}"' for word in words)


def _message(row: tuple[str, str, str, float]) -> StoredMessage:
    conversation_id, role, text, created_at = row
    return StoredMessage(
        conversation_id=conversation_id,
        role=MessageRole(role),
        text=text,
        said_at=_local_time(created_at),
    )


def _local_time(timestamp: float) -> datetime:
    return datetime.fromtimestamp(timestamp).astimezone()

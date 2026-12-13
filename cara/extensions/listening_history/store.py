import asyncio
import json
from collections.abc import Collection, Iterable
from datetime import datetime
from pathlib import Path
from types import TracebackType
from typing import Self

import aiosqlite

from .models import Play

_SCHEMA = """
CREATE TABLE IF NOT EXISTS plays (
    played_at REAL PRIMARY KEY,
    track TEXT NOT NULL,
    artists TEXT NOT NULL,
    album TEXT,
    track_uri TEXT NOT NULL,
    duration_seconds INTEGER,
    source_type TEXT,
    source_uri TEXT,
    source_name TEXT
);
CREATE TABLE IF NOT EXISTS sources (
    uri TEXT PRIMARY KEY,
    name TEXT
);
"""

_PLAY_COLUMNS = (
    "played_at, track, artists, album, track_uri, duration_seconds, "
    "source_type, source_uri, source_name"
)


class ListeningStore:
    """Archive the tracks the user played on Spotify in SQLite.

    Enter the store before use; it holds one connection.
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

    async def add_plays(self, plays: Iterable[Play]) -> int:
        """Archive the plays not archived yet and return how many were new."""
        connection = self._require_connection()
        rows = [
            (
                play.played_at.timestamp(),
                play.track,
                json.dumps(play.artists, ensure_ascii=False),
                play.album,
                play.track_uri,
                play.duration_seconds,
                play.source_type,
                play.source_uri,
                play.source_name,
            )
            for play in plays
        ]
        async with self._write_lock:
            before = connection.total_changes
            await connection.executemany(
                f"INSERT OR IGNORE INTO plays ({_PLAY_COLUMNS}) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                rows,
            )
            await connection.commit()
            return connection.total_changes - before

    async def plays(
        self,
        *,
        since: datetime | None = None,
        until: datetime | None = None,
        limit: int | None = None,
    ) -> list[Play]:
        """The archived plays in the period, most recent first."""
        connection = self._require_connection()
        where, parameters = _period("played_at", since, until)
        query = f"SELECT {_PLAY_COLUMNS} FROM plays{where} ORDER BY played_at DESC"
        if limit is not None:
            query += " LIMIT ?"
            parameters.append(limit)
        rows = await connection.execute_fetchall(query, parameters)
        return [_play(row) for row in rows]

    async def source_names(self, uris: Collection[str]) -> dict[str, str | None]:
        """The names already looked up for these sources, by URI.

        A URI that maps to ``None`` was looked up without revealing a name.
        """
        connection = self._require_connection()
        if not uris:
            return {}
        placeholders = ", ".join("?" for _ in uris)
        rows = await connection.execute_fetchall(
            f"SELECT uri, name FROM sources WHERE uri IN ({placeholders})",
            tuple(uris),
        )
        return {uri: name for uri, name in rows}  # noqa: C416 -- rows are untyped

    async def save_source_name(self, uri: str, name: str | None) -> None:
        connection = self._require_connection()
        async with self._write_lock:
            await connection.execute(
                "INSERT OR REPLACE INTO sources (uri, name) VALUES (?, ?)",
                (uri, name),
            )
            await connection.commit()

    def _require_connection(self) -> aiosqlite.Connection:
        if self._connection is None:
            raise RuntimeError("Enter the listening store before using it")
        return self._connection


def _period(
    column: str, since: datetime | None, until: datetime | None
) -> tuple[str, list[object]]:
    conditions: list[str] = []
    parameters: list[object] = []
    if since is not None:
        conditions.append(f"{column} >= ?")
        parameters.append(since.timestamp())
    if until is not None:
        conditions.append(f"{column} < ?")
        parameters.append(until.timestamp())
    where = f" WHERE {' AND '.join(conditions)}" if conditions else ""
    return where, parameters


def _play(row: aiosqlite.Row) -> Play:
    (
        played_at,
        track,
        artists,
        album,
        track_uri,
        duration_seconds,
        source_type,
        source_uri,
        source_name,
    ) = row
    return Play(
        played_at=_local_time(played_at),
        track=track,
        artists=tuple(json.loads(artists)),
        album=album,
        track_uri=track_uri,
        duration_seconds=duration_seconds,
        source_type=source_type,
        source_uri=source_uri,
        source_name=source_name,
    )


def _local_time(timestamp: float) -> datetime:
    return datetime.fromtimestamp(timestamp).astimezone()

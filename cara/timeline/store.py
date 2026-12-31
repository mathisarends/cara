import asyncio
import json
import sqlite3
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from cara.integrations import Event


@dataclass(frozen=True, slots=True)
class EventQuery:
    source: str
    event_type: str | None = None
    since: datetime | None = None
    until: datetime | None = None
    limit: int = 20


class Timeline:
    def __init__(self, path: Path) -> None:
        self._path = path
        self._revision = 0

    @property
    def revision(self) -> int:
        return self._revision

    async def cursor(self, source: str, worker: str) -> str | None:
        return await asyncio.to_thread(self._cursor, source, worker)

    async def append(
        self,
        source: str,
        worker: str,
        events: Sequence[Event],
        *,
        cursor: str | None = None,
    ) -> None:
        if events or cursor is not None:
            await asyncio.to_thread(self._append, source, worker, events, cursor=cursor)
            if events:
                self._revision += 1

    async def recent(self, query: EventQuery) -> list[Event]:
        return await asyncio.to_thread(self._recent, query)

    async def take_notices(
        self, sources: Sequence[str], types: Sequence[str], since: datetime
    ) -> list[tuple[str, Event]]:
        return await asyncio.to_thread(self._take_notices, sources, types, since)

    def _cursor(self, source: str, worker: str) -> str | None:
        with self._connection() as db:
            row = db.execute(
                "SELECT cursor FROM cursors WHERE source = ? AND worker = ?",
                (source, worker),
            ).fetchone()
            return row[0] if row else None

    def _append(
        self, source: str, worker: str, events: Sequence[Event], *, cursor: str | None
    ) -> None:
        with self._connection() as db:
            db.executemany(
                """INSERT INTO events(source, id, type, occurred_at, data)
                   VALUES (?, ?, ?, ?, ?) ON CONFLICT(source, id) DO NOTHING""",
                (
                    (
                        source,
                        event.id,
                        event.type,
                        _utc(event.occurred_at),
                        json.dumps(dict(event.data), allow_nan=False),
                    )
                    for event in events
                ),
            )
            if cursor is not None:
                db.execute(
                    """INSERT INTO cursors VALUES (?, ?, ?)
                       ON CONFLICT(source, worker)
                       DO UPDATE SET cursor = excluded.cursor""",
                    (source, worker, cursor),
                )

    def _recent(self, query: EventQuery) -> list[Event]:
        with self._connection() as db:
            rows = db.execute(
                """SELECT * FROM events WHERE source = :source
                   AND (:type IS NULL OR type = :type)
                   AND (:since IS NULL OR occurred_at >= :since)
                   AND (:until IS NULL OR occurred_at < :until)
                   ORDER BY occurred_at DESC, id LIMIT :limit""",
                {
                    "source": query.source,
                    "type": query.event_type,
                    "since": _utc(query.since) if query.since else None,
                    "until": _utc(query.until) if query.until else None,
                    "limit": query.limit,
                },
            )
            return [_event(row) for row in rows]

    def _take_notices(
        self, sources: Sequence[str], types: Sequence[str], since: datetime
    ) -> list[tuple[str, Event]]:
        with self._connection() as db:
            rows = db.execute(
                """UPDATE events SET notified = 1
                   WHERE notified = 0 AND occurred_at >= ?
                   AND source IN (SELECT value FROM json_each(?))
                   AND type IN (SELECT value FROM json_each(?))
                   RETURNING *""",
                (_utc(since), json.dumps(list(sources)), json.dumps(list(types))),
            )
            return [(row["source"], _event(row)) for row in rows]

    @contextmanager
    def _connection(self) -> Generator[sqlite3.Connection]:
        db = sqlite3.connect(self._path)
        db.row_factory = sqlite3.Row
        try:
            db.executescript(_SCHEMA)
            with db:
                yield db
        finally:
            db.close()


def _utc(moment: datetime) -> str:
    if moment.utcoffset() is None:
        raise ValueError("Timeline timestamps must include an offset")
    return moment.astimezone(UTC).isoformat()


def _event(row: sqlite3.Row) -> Event:
    return Event(
        id=row["id"],
        type=row["type"],
        occurred_at=datetime.fromisoformat(row["occurred_at"]),
        data=json.loads(row["data"]),
    )


_SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    source TEXT NOT NULL, id TEXT NOT NULL, type TEXT NOT NULL,
    occurred_at TEXT NOT NULL, data TEXT NOT NULL,
    notified INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (source, id)
);
CREATE INDEX IF NOT EXISTS by_source_time ON events(source, occurred_at DESC, id);
CREATE TABLE IF NOT EXISTS cursors (
    source TEXT NOT NULL, worker TEXT NOT NULL, cursor TEXT NOT NULL,
    PRIMARY KEY (source, worker)
);
"""

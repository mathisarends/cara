import asyncio
import time
import uuid
from datetime import datetime
from pathlib import Path
from types import TracebackType
from typing import Self

import aiosqlite
from harnessed.sessions import SessionCommit, StoredSession

from .models import (
    Automation,
    AutomationKind,
    AutomationRun,
    AutomationStatus,
    Notice,
    RunOutcome,
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS automations (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    instruction TEXT NOT NULL,
    status TEXT NOT NULL,
    next_run_at REAL,
    created_at REAL NOT NULL,
    cron TEXT,
    timezone TEXT
);
CREATE INDEX IF NOT EXISTS automations_due ON automations (status, next_run_at);
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY,
    automation_id TEXT NOT NULL REFERENCES automations (id),
    due_at REAL NOT NULL,
    started_at REAL NOT NULL,
    outcome TEXT,
    detail TEXT
);
CREATE TABLE IF NOT EXISTS task_snapshots (
    session_id TEXT PRIMARY KEY,
    sequence INTEGER NOT NULL,
    document TEXT NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS task_journal (
    session_id TEXT NOT NULL,
    sequence INTEGER NOT NULL,
    document TEXT NOT NULL,
    PRIMARY KEY (session_id, sequence)
);
CREATE TABLE IF NOT EXISTS notices (
    id INTEGER PRIMARY KEY,
    text TEXT NOT NULL,
    created_at REAL NOT NULL,
    delivered_at REAL
);
"""

# Runs the heartbeat looks at again because they did not do what was asked.
_UNSUCCESSFUL = (RunOutcome.FAILED, RunOutcome.MISSED, RunOutcome.INTERRUPTED)

_COLUMNS = (
    "id, kind, instruction, status, next_run_at, created_at, cron, timezone, "
    "room_id, follow_up"
)
# Columns added after the first release, with their type.
_ADDED_COLUMNS = {"room_id": "TEXT", "follow_up": "TEXT"}


class AutomationStore:
    """Persist automations, a log of their runs and the sessions of background tasks.

    Claiming a run commits the automation's next state before the run starts,
    so a run that Cara does not finish is never repeated. ``read`` and
    ``write`` make the store the session store of task workers, so a follow-up
    continues where the task left off. Enter the store before use; it holds
    one connection.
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
            await connection.execute("BEGIN IMMEDIATE")
            columns = await connection.execute_fetchall(
                "PRAGMA table_info(automations)"
            )
            existing = {row[1] for row in columns}
            for column, column_type in _ADDED_COLUMNS.items():
                if column not in existing:
                    await connection.execute(
                        f"ALTER TABLE automations ADD COLUMN {column} {column_type}"
                    )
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

    async def add(
        self,
        kind: AutomationKind,
        instruction: str,
        next_run_at: datetime,
        *,
        cron: str | None = None,
        timezone: str | None = None,
        room_id: str | None = None,
    ) -> Automation:
        connection = self._require_connection()
        automation_id = uuid.uuid4().hex[:8]
        async with self._write_lock:
            await connection.execute(
                f"INSERT INTO automations ({_COLUMNS}) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)",
                (
                    automation_id,
                    kind,
                    instruction,
                    AutomationStatus.SCHEDULED,
                    next_run_at.timestamp(),
                    time.time(),
                    cron,
                    timezone,
                    room_id,
                ),
            )
            await connection.commit()
        automation = await self.automation(automation_id)
        assert automation is not None
        return automation

    async def cancel(self, automation_id: str) -> Automation | None:
        """Cancel a scheduled automation; ``None`` if none has this ID."""
        connection = self._require_connection()
        async with self._write_lock:
            await connection.execute(
                "UPDATE automations SET status = ?, next_run_at = NULL "
                "WHERE id = ? AND status = 'scheduled'",
                (AutomationStatus.CANCELLED, automation_id),
            )
            await connection.commit()
        return await self.automation(automation_id)

    async def finish(
        self, automation_id: str, status: AutomationStatus
    ) -> Automation | None:
        """Move a running background task to its final status."""
        connection = self._require_connection()
        async with self._write_lock:
            await connection.execute(
                "UPDATE automations SET status = ?, follow_up = NULL "
                "WHERE id = ? AND status = 'running'",
                (status, automation_id),
            )
            await connection.commit()
        return await self.automation(automation_id)

    async def follow_up(
        self, automation_id: str, message: str, at: datetime
    ) -> Automation | None:
        """Schedule a finished background task to work on ``message`` next.

        Returns ``None`` unless the automation is a task that has finished.
        """
        connection = self._require_connection()
        async with self._write_lock:
            cursor = await connection.execute(
                "UPDATE automations SET status = ?, next_run_at = ?, follow_up = ? "
                "WHERE id = ? AND kind = ? AND status IN (?, ?)",
                (
                    AutomationStatus.SCHEDULED,
                    at.timestamp(),
                    message,
                    automation_id,
                    AutomationKind.TASK,
                    AutomationStatus.DONE,
                    AutomationStatus.FAILED,
                ),
            )
            await connection.commit()
        if cursor.rowcount == 0:
            return None
        return await self.automation(automation_id)

    async def automation(self, automation_id: str) -> Automation | None:
        automations = await self._automations("WHERE id = ?", (automation_id,))
        return automations[0] if automations else None

    async def automations(self, *, include_finished: bool = False) -> list[Automation]:
        """List automations by their next run, then running tasks and the finished ones."""
        where = "" if include_finished else "WHERE status IN ('scheduled', 'running')"
        return await self._automations(
            f"{where} ORDER BY next_run_at IS NULL, next_run_at, created_at DESC", ()
        )

    async def due(self, now: datetime) -> list[Automation]:
        return await self._automations(
            "WHERE status = 'scheduled' AND next_run_at <= ? ORDER BY next_run_at",
            (now.timestamp(),),
        )

    async def next_run_at(self) -> datetime | None:
        connection = self._require_connection()
        async with connection.execute(
            "SELECT MIN(next_run_at) FROM automations WHERE status = 'scheduled'"
        ) as cursor:
            row = await cursor.fetchone()
        if row is None or row[0] is None:
            return None
        return _local_time(row[0])

    async def claim(
        self,
        automation: Automation,
        *,
        status: AutomationStatus,
        next_run_at: datetime | None,
    ) -> int | None:
        """Move a due automation to its next state and log the run as started.

        Returns the run's ID, or ``None`` if the automation is no longer
        scheduled, for example because the user cancelled it.
        """
        due_at = automation.next_run_at
        if due_at is None:
            raise ValueError(f"Automation {automation.automation_id} is not due")
        connection = self._require_connection()
        following = None if next_run_at is None else next_run_at.timestamp()
        async with self._write_lock:
            try:
                cursor = await connection.execute(
                    "UPDATE automations SET status = ?, next_run_at = ? "
                    "WHERE id = ? AND status = 'scheduled'",
                    (status, following, automation.automation_id),
                )
                if cursor.rowcount == 0:
                    await connection.rollback()
                    return None
                cursor = await connection.execute(
                    "INSERT INTO runs (automation_id, due_at, started_at) "
                    "VALUES (?, ?, ?)",
                    (automation.automation_id, due_at.timestamp(), time.time()),
                )
                await connection.commit()
            except BaseException:
                await connection.rollback()
                raise
        run_id = cursor.lastrowid
        assert run_id is not None
        return run_id

    async def finish_run(
        self, run_id: int, outcome: RunOutcome, detail: str | None = None
    ) -> None:
        connection = self._require_connection()
        async with self._write_lock:
            await connection.execute(
                "UPDATE runs SET outcome = ?, detail = ? WHERE id = ?",
                (outcome, detail, run_id),
            )
            await connection.commit()

    async def interrupt_unfinished_runs(self) -> None:
        """Mark runs that an earlier process left unfinished as interrupted.

        The background tasks among them have no result and count as failed.
        """
        connection = self._require_connection()
        async with self._write_lock:
            await connection.execute(
                "UPDATE runs SET outcome = ? WHERE outcome IS NULL",
                (RunOutcome.INTERRUPTED,),
            )
            await connection.execute(
                "UPDATE automations SET status = ?, follow_up = NULL "
                "WHERE status = 'running'",
                (AutomationStatus.FAILED,),
            )
            await connection.commit()

    async def runs(self, automation_id: str) -> list[AutomationRun]:
        return await self._runs("WHERE automation_id = ?", (automation_id,))

    async def unsuccessful_runs(self, since: datetime) -> list[AutomationRun]:
        """Runs started since ``since`` that failed, were missed or were interrupted."""
        placeholders = ", ".join("?" for _ in _UNSUCCESSFUL)
        return await self._runs(
            f"WHERE started_at >= ? AND outcome IN ({placeholders})",
            (since.timestamp(), *_UNSUCCESSFUL),
        )

    async def read(self, session_id: str) -> StoredSession | None:
        connection = self._require_connection()
        rows = await connection.execute_fetchall(
            "SELECT sequence, document FROM task_snapshots WHERE session_id = ?",
            (session_id,),
        )
        if not rows:
            return None
        ((sequence, document),) = rows
        journal = await connection.execute_fetchall(
            "SELECT document FROM task_journal WHERE session_id = ? AND sequence >= ? "
            "ORDER BY sequence",
            (session_id, sequence),
        )
        documents = [row[0] for row in journal]
        return StoredSession(document, documents)

    async def write(self, commit: SessionCommit) -> None:
        connection = self._require_connection()
        session_id = commit.session_id
        now = time.time()
        entries = [
            (session_id, entry.sequence, entry.to_json()) for entry in commit.journal
        ]
        async with self._write_lock:
            try:
                await connection.executemany(
                    "INSERT OR IGNORE INTO task_journal (session_id, sequence, document) "
                    "VALUES (?, ?, ?)",
                    entries,
                )
                snapshot = commit.snapshot
                if snapshot is not None:
                    await connection.execute(
                        "INSERT INTO task_snapshots "
                        "(session_id, sequence, document, updated_at) "
                        "VALUES (?, ?, ?, ?) ON CONFLICT (session_id) DO UPDATE SET "
                        "sequence = excluded.sequence, document = excluded.document",
                        (session_id, snapshot.sequence, snapshot.to_json(), now),
                    )
                await connection.execute(
                    "UPDATE task_snapshots SET updated_at = ? WHERE session_id = ?",
                    (now, session_id),
                )
                await connection.commit()
            except BaseException:
                await connection.rollback()
                raise

    async def last_task_activity(self, session_id: str) -> datetime | None:
        """When the task session last changed, or ``None`` if none is stored."""
        connection = self._require_connection()
        rows = await connection.execute_fetchall(
            "SELECT updated_at FROM task_snapshots WHERE session_id = ?",
            (session_id,),
        )
        for (updated_at,) in rows:
            return _local_time(updated_at)
        return None

    async def prune_task_sessions(self, before: datetime) -> None:
        """Forget the task sessions that have not changed since ``before``."""
        connection = self._require_connection()
        async with self._write_lock:
            await connection.execute(
                "DELETE FROM task_journal WHERE session_id IN (SELECT session_id "
                "FROM task_snapshots WHERE updated_at < ?)",
                (before.timestamp(),),
            )
            await connection.execute(
                "DELETE FROM task_snapshots WHERE updated_at < ?",
                (before.timestamp(),),
            )
            await connection.commit()

    async def add_notice(self, text: str) -> None:
        """Keep ``text`` for the user; a notice already waiting is not added again."""
        connection = self._require_connection()
        async with self._write_lock:
            await connection.execute(
                "INSERT INTO notices (text, created_at) SELECT ?, ? WHERE NOT EXISTS "
                "(SELECT 1 FROM notices WHERE text = ? AND delivered_at IS NULL)",
                (text, time.time(), text),
            )
            await connection.commit()

    async def pending_notices(self) -> list[Notice]:
        notices = await self._notices()
        return [notice for _, notice in notices]

    async def take_notices(self) -> list[Notice]:
        """Return the notices waiting for the user and mark them as delivered."""
        connection = self._require_connection()
        async with self._write_lock:
            notices = await self._notices()
            delivered_at = time.time()
            rows = [(delivered_at, notice_id) for notice_id, _ in notices]
            await connection.executemany(
                "UPDATE notices SET delivered_at = ? WHERE id = ?", rows
            )
            await connection.commit()
        return [notice for _, notice in notices]

    async def _notices(self) -> list[tuple[int, Notice]]:
        connection = self._require_connection()
        async with connection.execute(
            "SELECT id, text, created_at FROM notices "
            "WHERE delivered_at IS NULL ORDER BY id"
        ) as cursor:
            rows = await cursor.fetchall()
        return [
            (notice_id, Notice(text, _local_time(created_at)))
            for notice_id, text, created_at in rows
        ]

    async def _runs(
        self, clause: str, parameters: tuple[object, ...]
    ) -> list[AutomationRun]:
        connection = self._require_connection()
        async with connection.execute(
            "SELECT automation_id, due_at, started_at, outcome, detail FROM runs "
            f"{clause} ORDER BY id",
            parameters,
        ) as cursor:
            rows = await cursor.fetchall()
        return [
            AutomationRun(
                automation_id=automation_id,
                due_at=_local_time(due_at),
                started_at=_local_time(started_at),
                outcome=None if outcome is None else RunOutcome(outcome),
                detail=detail,
            )
            for automation_id, due_at, started_at, outcome, detail in rows
        ]

    async def _automations(
        self, clause: str, parameters: tuple[object, ...]
    ) -> list[Automation]:
        connection = self._require_connection()
        async with connection.execute(
            f"SELECT {_COLUMNS} FROM automations {clause}", parameters
        ) as cursor:
            cursor.row_factory = aiosqlite.Row
            rows = await cursor.fetchall()
        return [_automation(row) for row in rows]

    def _require_connection(self) -> aiosqlite.Connection:
        if self._connection is None:
            raise RuntimeError("Enter the automation store before using it")
        return self._connection


def _automation(row: aiosqlite.Row) -> Automation:
    next_run_at = row["next_run_at"]
    return Automation(
        automation_id=row["id"],
        kind=AutomationKind(row["kind"]),
        instruction=row["instruction"],
        status=AutomationStatus(row["status"]),
        next_run_at=None if next_run_at is None else _local_time(next_run_at),
        created_at=_local_time(row["created_at"]),
        cron=row["cron"],
        timezone=row["timezone"],
        room_id=row["room_id"],
        follow_up=row["follow_up"],
    )


def _local_time(timestamp: float) -> datetime:
    return datetime.fromtimestamp(timestamp).astimezone()

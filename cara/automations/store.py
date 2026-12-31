import asyncio
import time
import uuid
from dataclasses import replace
from datetime import date, datetime
from pathlib import Path
from types import TracebackType
from typing import Self

import aiosqlite

from . import queries
from .alarms import (
    Alarm,
    AlarmDay,
    AlarmSchedule,
    DayPlan,
    clock_time,
    local_date,
    next_ring,
)
from .models import (
    Automation,
    AutomationKind,
    AutomationRun,
    AutomationStatus,
    RoomEntry,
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
-- Background tasks once kept their sessions here; their workers keep them now.
DROP TABLE IF EXISTS task_snapshots;
DROP TABLE IF EXISTS task_journal;
CREATE TABLE IF NOT EXISTS alarms (
    automation_id TEXT PRIMARY KEY REFERENCES automations (id),
    label TEXT,
    wake_up TEXT,
    time_of_day TEXT NOT NULL,
    days TEXT NOT NULL,
    once_on TEXT,
    enabled INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS alarm_days (
    automation_id TEXT NOT NULL REFERENCES automations (id),
    day TEXT NOT NULL,
    plan TEXT NOT NULL,
    rings_at TEXT,
    PRIMARY KEY (automation_id, day)
);
-- Heartbeat notices were once kept here; the heartbeat keeps them now.
DROP TABLE IF EXISTS notices;
"""

_COLUMNS = (
    "id, kind, instruction, status, next_run_at, created_at, cron, timezone, "
    "room_id, follow_up, workspace, room_entry"
)
_ADDED_COLUMNS = {
    "room_id": "TEXT",
    "follow_up": "TEXT",
    "workspace": "TEXT",
    "room_entry": "TEXT",
}

_ALARM_COLUMNS = (
    "a.id, a.timezone, a.room_id, a.next_run_at, s.label, s.wake_up, "
    "s.time_of_day, s.days, s.once_on, s.enabled"
)
_UNLABELLED_ALARM = "Wake-up alarm"


class AutomationStore:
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
        workspace: str | None = None,
    ) -> Automation:
        connection = self._require_connection()
        automation_id = uuid.uuid4().hex[:8]
        async with self._write_lock:
            await connection.execute(
                f"INSERT INTO automations ({_COLUMNS}) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, NULL)",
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
                    workspace,
                ),
            )
            await connection.commit()
        automation = await self.automation(automation_id)
        assert automation is not None
        return automation

    async def add_trigger(
        self, instruction: str, room_entry: RoomEntry, *, room_id: str | None
    ) -> Automation:
        connection = self._require_connection()
        automation_id = uuid.uuid4().hex[:8]
        async with self._write_lock:
            await connection.execute(
                "INSERT INTO automations "
                "(id, kind, instruction, status, created_at, room_id, room_entry) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    automation_id,
                    AutomationKind.TRIGGER,
                    instruction,
                    AutomationStatus.SCHEDULED,
                    time.time(),
                    room_id,
                    queries.ROOM_ENTRY_ADAPTER.dump_json(room_entry).decode(),
                ),
            )
            await connection.commit()
        automation = await self.automation(automation_id)
        assert automation is not None
        return automation

    async def cancel(self, automation_id: str) -> Automation | None:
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

    async def describe_unsuccessful_runs(self, since: datetime) -> list[str]:
        connection = self._require_connection()
        lines = []
        for run in await queries.unsuccessful_runs(connection, since):
            automation = await self.automation(run.automation_id)
            if automation is None:
                continue
            due_at = run.due_at.strftime("%H:%M on %A")
            line = (
                f"- The {automation.kind} '{automation.instruction}' due at "
                f"{due_at}: {run.outcome}"
            )
            if run.detail:
                line += f" ({run.detail})"
            lines.append(line)
        return lines

    async def automation(self, automation_id: str) -> Automation | None:
        automations = await self._automations("WHERE id = ?", (automation_id,))
        return automations[0] if automations else None

    async def automations(self, *, include_finished: bool = False) -> list[Automation]:
        where = "" if include_finished else "WHERE status IN ('scheduled', 'running')"
        return await self._automations(
            f"{where} ORDER BY next_run_at IS NULL, next_run_at, created_at DESC", ()
        )

    async def due(self, now: datetime) -> list[Automation]:
        return await self._automations(
            "WHERE status = 'scheduled' AND next_run_at <= ? ORDER BY next_run_at",
            (now.timestamp(),),
        )

    async def triggers(self) -> list[Automation]:
        return await self._automations(
            "WHERE status = 'scheduled' AND kind = ? ORDER BY created_at",
            (AutomationKind.TRIGGER,),
        )

    async def claim_trigger(
        self, automation_id: str, now: datetime, status: AutomationStatus
    ) -> int | None:
        async with self._write_lock:
            return await self._claim_while_locked(
                automation_id, now, status, next_run_at=None
            )

    async def next_run_at(self) -> datetime | None:
        connection = self._require_connection()
        async with connection.execute(
            "SELECT MIN(next_run_at) FROM automations WHERE status = 'scheduled'"
        ) as cursor:
            row = await cursor.fetchone()
        if row is None or row[0] is None:
            return None
        return queries.local_datetime(row[0])

    async def claim(
        self,
        automation: Automation,
        *,
        status: AutomationStatus,
        next_run_at: datetime | None,
    ) -> int | None:
        due_at = automation.next_run_at
        if due_at is None:
            raise ValueError(f"Automation {automation.automation_id} is not due")
        async with self._write_lock:
            return await self._claim_while_locked(
                automation.automation_id, due_at, status, next_run_at=next_run_at
            )

    async def claim_alarm(self, alarm: Automation, now: datetime) -> int | None:
        due_at = alarm.next_run_at
        if due_at is None:
            raise ValueError(f"Alarm {alarm.automation_id} is not due")
        async with self._write_lock:
            current = await self._alarms("AND a.id = ?", (alarm.automation_id,))
            if not current or current[0].next_ring_at != due_at:
                return None
            schedule = current[0].schedule
            following = next_ring(schedule, now)
            status = AutomationStatus.SCHEDULED
            if schedule.once_on is not None and following is None:
                status = AutomationStatus.DONE
            return await self._claim_while_locked(
                alarm.automation_id, due_at, status, next_run_at=following
            )

    async def add_alarm(
        self,
        schedule: AlarmSchedule,
        *,
        label: str | None,
        wake_up: str | None,
        room_id: str | None,
        now: datetime,
    ) -> Alarm:
        connection = self._require_connection()
        automation_id = uuid.uuid4().hex[:8]
        async with self._write_lock:
            try:
                await connection.execute(
                    f"INSERT INTO automations ({_COLUMNS}) "
                    "VALUES (?, ?, ?, ?, NULL, ?, NULL, ?, ?, NULL, NULL, NULL)",
                    (
                        automation_id,
                        AutomationKind.ALARM,
                        label or _UNLABELLED_ALARM,
                        AutomationStatus.SCHEDULED,
                        time.time(),
                        schedule.timezone,
                        room_id,
                    ),
                )
                await self._write_alarm(automation_id, schedule, label, wake_up=wake_up)
                await self._reschedule_alarm(automation_id, now)
                await connection.commit()
            except BaseException:
                await connection.rollback()
                raise
        return await self._open_alarm(automation_id)

    async def update_alarm(self, alarm: Alarm, *, now: datetime) -> Alarm | None:
        connection = self._require_connection()
        alarm_id = alarm.automation_id
        async with self._write_lock:
            try:
                cursor = await connection.execute(
                    "UPDATE automations SET instruction = ?, room_id = ? "
                    "WHERE id = ? AND kind = ? AND status = 'scheduled'",
                    (
                        alarm.label or _UNLABELLED_ALARM,
                        alarm.room_id,
                        alarm_id,
                        AutomationKind.ALARM,
                    ),
                )
                if cursor.rowcount == 0:
                    await connection.rollback()
                    return None
                await self._write_alarm(
                    alarm_id, alarm.schedule, alarm.label, wake_up=alarm.wake_up
                )
                await self._reschedule_alarm(alarm_id, now)
                await connection.commit()
            except BaseException:
                await connection.rollback()
                raise
        return await self._open_alarm(alarm_id)

    async def plan_alarm_day(
        self, alarm_id: str, change: AlarmDay, now: datetime
    ) -> Alarm | None:
        connection = self._require_connection()
        rings_at = None
        if change.rings_at is not None:
            rings_at = change.rings_at.isoformat(timespec="minutes")
        async with self._write_lock:
            if not await self._alarms("AND a.id = ?", (alarm_id,)):
                return None
            try:
                await connection.execute(
                    "INSERT INTO alarm_days (automation_id, day, plan, rings_at) "
                    "VALUES (?, ?, ?, ?) ON CONFLICT (automation_id, day) DO UPDATE "
                    "SET plan = excluded.plan, rings_at = excluded.rings_at",
                    (alarm_id, change.day.isoformat(), change.plan, rings_at),
                )
                await self._reschedule_alarm(alarm_id, now)
                await connection.commit()
            except BaseException:
                await connection.rollback()
                raise
        return await self._open_alarm(alarm_id)

    async def clear_alarm_day(
        self, alarm_id: str, day: date, now: datetime
    ) -> Alarm | None:
        connection = self._require_connection()
        async with self._write_lock:
            if not await self._alarms("AND a.id = ?", (alarm_id,)):
                return None
            try:
                await connection.execute(
                    "DELETE FROM alarm_days WHERE automation_id = ? AND day = ?",
                    (alarm_id, day.isoformat()),
                )
                await self._reschedule_alarm(alarm_id, now)
                await connection.commit()
            except BaseException:
                await connection.rollback()
                raise
        return await self._open_alarm(alarm_id)

    async def alarm(self, alarm_id: str) -> Alarm | None:
        alarms = await self._alarms("AND a.id = ?", (alarm_id,))
        return alarms[0] if alarms else None

    async def alarms(self) -> list[Alarm]:
        return await self._alarms("", ())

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
        connection = self._require_connection()
        return await queries.runs(connection, automation_id)

    async def last_run_at(self, automation_id: str) -> datetime | None:
        connection = self._require_connection()
        return await queries.last_run_at(connection, automation_id)

    async def _claim_while_locked(
        self,
        automation_id: str,
        due_at: datetime,
        status: AutomationStatus,
        *,
        next_run_at: datetime | None,
    ) -> int | None:
        connection = self._require_connection()
        following = None if next_run_at is None else next_run_at.timestamp()
        try:
            cursor = await connection.execute(
                "UPDATE automations SET status = ?, next_run_at = ? "
                "WHERE id = ? AND status = 'scheduled'",
                (status, following, automation_id),
            )
            if cursor.rowcount == 0:
                await connection.rollback()
                return None
            cursor = await connection.execute(
                "INSERT INTO runs (automation_id, due_at, started_at) VALUES (?, ?, ?)",
                (automation_id, due_at.timestamp(), time.time()),
            )
            await connection.commit()
        except BaseException:
            await connection.rollback()
            raise
        run_id = cursor.lastrowid
        assert run_id is not None
        return run_id

    async def _write_alarm(
        self,
        automation_id: str,
        schedule: AlarmSchedule,
        label: str | None,
        *,
        wake_up: str | None,
    ) -> None:
        connection = self._require_connection()
        once_on = None if schedule.once_on is None else schedule.once_on.isoformat()
        await connection.execute(
            "INSERT INTO alarms "
            "(automation_id, label, wake_up, time_of_day, days, once_on, enabled) "
            "VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT (automation_id) DO UPDATE SET "
            "label = excluded.label, wake_up = excluded.wake_up, "
            "time_of_day = excluded.time_of_day, "
            "days = excluded.days, once_on = excluded.once_on, "
            "enabled = excluded.enabled",
            (
                automation_id,
                label,
                wake_up,
                schedule.time_of_day.isoformat(timespec="minutes"),
                ",".join(schedule.days),
                once_on,
                schedule.enabled,
            ),
        )

    async def _reschedule_alarm(self, automation_id: str, now: datetime) -> None:
        connection = self._require_connection()
        (alarm,) = await self._alarms("AND a.id = ?", (automation_id,))
        today = local_date(now, alarm.schedule.timezone)
        await connection.execute(
            "DELETE FROM alarm_days WHERE automation_id = ? AND day < ?",
            (automation_id, today.isoformat()),
        )
        coming = tuple(
            change for change in alarm.schedule.exceptions if change.day >= today
        )
        schedule = replace(alarm.schedule, exceptions=coming)
        following = next_ring(schedule, now)
        await connection.execute(
            "UPDATE automations SET next_run_at = ? WHERE id = ?",
            (None if following is None else following.timestamp(), automation_id),
        )

    async def _open_alarm(self, alarm_id: str) -> Alarm:
        alarm = await self.alarm(alarm_id)
        assert alarm is not None
        return alarm

    async def _alarms(self, clause: str, parameters: tuple[object, ...]) -> list[Alarm]:
        connection = self._require_connection()
        rows = await connection.execute_fetchall(
            f"SELECT {_ALARM_COLUMNS} FROM automations a "
            "JOIN alarms s ON s.automation_id = a.id "
            f"WHERE a.status = 'scheduled' {clause} "
            "ORDER BY a.next_run_at IS NULL, a.next_run_at, a.created_at",
            parameters,
        )
        day_rows = await connection.execute_fetchall(
            "SELECT automation_id, day, plan, rings_at FROM alarm_days ORDER BY day"
        )
        changes: dict[str, list[AlarmDay]] = {}
        for automation_id, day, plan, rings_at in day_rows:
            change = AlarmDay(
                day=date.fromisoformat(day),
                plan=DayPlan(plan),
                rings_at=None if rings_at is None else clock_time(rings_at),
            )
            changes.setdefault(automation_id, []).append(change)
        alarms = []
        for row in rows:
            automation_id = row[0]
            alarm_changes = changes.get(automation_id, [])
            alarm = queries.alarm_from_row(row, tuple(alarm_changes))
            alarms.append(alarm)
        return alarms

    async def _automations(
        self, clause: str, parameters: tuple[object, ...]
    ) -> list[Automation]:
        connection = self._require_connection()
        async with connection.execute(
            f"SELECT {_COLUMNS} FROM automations {clause}", parameters
        ) as cursor:
            cursor.row_factory = aiosqlite.Row
            rows = await cursor.fetchall()
        return [queries.automation_from_row(row) for row in rows]

    def _require_connection(self) -> aiosqlite.Connection:
        if self._connection is None:
            raise RuntimeError("Enter the automation store before using it")
        return self._connection

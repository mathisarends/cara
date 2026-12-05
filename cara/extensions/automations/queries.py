from datetime import date, datetime

import aiosqlite

from .alarms import clock_time, weekdays
from .models import (
    Alarm,
    AlarmDay,
    AlarmSchedule,
    Automation,
    AutomationKind,
    AutomationRun,
    AutomationStatus,
    RunOutcome,
    Weekday,
)

# Runs the heartbeat looks at again because they did not do what was asked.
_UNSUCCESSFUL = (RunOutcome.FAILED, RunOutcome.MISSED, RunOutcome.INTERRUPTED)


async def runs(
    connection: aiosqlite.Connection, automation_id: str
) -> list[AutomationRun]:
    return await _read_runs(connection, "WHERE automation_id = ?", (automation_id,))


async def unsuccessful_runs(
    connection: aiosqlite.Connection, since: datetime
) -> list[AutomationRun]:
    """Runs started since ``since`` that failed, were missed or were interrupted."""
    placeholders = ", ".join("?" for _ in _UNSUCCESSFUL)
    return await _read_runs(
        connection,
        f"WHERE started_at >= ? AND outcome IN ({placeholders})",
        (since.timestamp(), *_UNSUCCESSFUL),
    )


async def last_run_at(
    connection: aiosqlite.Connection, automation_id: str
) -> datetime | None:
    """When the latest run of the automation started, or ``None`` before its first."""
    rows = await connection.execute_fetchall(
        "SELECT MAX(started_at) FROM runs WHERE automation_id = ?",
        (automation_id,),
    )
    for (started_at,) in rows:
        if started_at is not None:
            return local_datetime(started_at)
    return None


def automation_from_row(row: aiosqlite.Row) -> Automation:
    next_run_at = row["next_run_at"]
    return Automation(
        automation_id=row["id"],
        kind=AutomationKind(row["kind"]),
        instruction=row["instruction"],
        status=AutomationStatus(row["status"]),
        next_run_at=None if next_run_at is None else local_datetime(next_run_at),
        created_at=local_datetime(row["created_at"]),
        cron=row["cron"],
        timezone=row["timezone"],
        room_id=row["room_id"],
        follow_up=row["follow_up"],
        workspace=row["workspace"],
    )


def alarm_from_row(row: aiosqlite.Row, changes: tuple[AlarmDay, ...]) -> Alarm:
    (
        automation_id,
        timezone,
        room_id,
        next_run_at,
        label,
        wake_up,
        time_of_day,
        days,
        once_on,
        enabled,
    ) = row
    alarm_days = weekdays(Weekday(day) for day in days.split(",") if day)
    schedule = AlarmSchedule(
        time_of_day=clock_time(time_of_day),
        days=alarm_days,
        once_on=None if once_on is None else date.fromisoformat(once_on),
        timezone=timezone,
        enabled=bool(enabled),
        exceptions=changes,
    )
    return Alarm(
        automation_id=automation_id,
        label=label,
        wake_up=wake_up,
        schedule=schedule,
        room_id=room_id,
        next_ring_at=None if next_run_at is None else local_datetime(next_run_at),
    )


def local_datetime(timestamp: float) -> datetime:
    return datetime.fromtimestamp(timestamp).astimezone()


async def _read_runs(
    connection: aiosqlite.Connection, clause: str, parameters: tuple[object, ...]
) -> list[AutomationRun]:
    async with connection.execute(
        "SELECT automation_id, due_at, started_at, outcome, detail FROM runs "
        f"{clause} ORDER BY id",
        parameters,
    ) as cursor:
        rows = await cursor.fetchall()
    return [
        AutomationRun(
            automation_id=automation_id,
            due_at=local_datetime(due_at),
            started_at=local_datetime(started_at),
            outcome=None if outcome is None else RunOutcome(outcome),
            detail=detail,
        )
        for automation_id, due_at, started_at, outcome, detail in rows
    ]

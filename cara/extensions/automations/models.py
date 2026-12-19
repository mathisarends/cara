from dataclasses import dataclass
from datetime import date, datetime, time
from enum import StrEnum

from pydantic import with_config


class AutomationKind(StrEnum):
    REMINDER = "reminder"
    ROUTINE = "routine"
    TASK = "task"
    ALARM = "alarm"


class Weekday(StrEnum):
    MONDAY = "monday"
    TUESDAY = "tuesday"
    WEDNESDAY = "wednesday"
    THURSDAY = "thursday"
    FRIDAY = "friday"
    SATURDAY = "saturday"
    SUNDAY = "sunday"


class DayPlan(StrEnum):
    RING = "ring"
    OFF = "off"


@with_config(
    json_schema_extra={
        "description": "How an alarm departs from its schedule on a single date."
    }
)
@dataclass(frozen=True, slots=True)
class AlarmDay:
    day: date
    plan: DayPlan
    rings_at: time | None = None


@dataclass(frozen=True, slots=True)
class AlarmSchedule:
    time_of_day: time
    days: tuple[Weekday, ...]
    once_on: date | None
    timezone: str
    enabled: bool = True
    exceptions: tuple[AlarmDay, ...] = ()


@dataclass(frozen=True, slots=True)
class Alarm:
    automation_id: str
    label: str | None
    wake_up: str | None
    schedule: AlarmSchedule
    room_id: str | None
    next_ring_at: datetime | None


@with_config(
    json_schema_extra={
        "description": "When an alarm wakes the user on one of the coming days."
    }
)
@dataclass(frozen=True, slots=True)
class PlannedRing:
    automation_id: str
    label: str | None
    day: date
    weekday: Weekday
    rings_at: time | None
    changed: bool


@dataclass(frozen=True, slots=True)
class AlarmOverview:
    alarms: tuple[Alarm, ...]
    upcoming: tuple[PlannedRing, ...]


class AutomationStatus(StrEnum):
    SCHEDULED = "scheduled"
    RUNNING = "running"
    DONE = "done"
    MISSED = "missed"
    CANCELLED = "cancelled"
    FAILED = "failed"


class RunOutcome(StrEnum):
    COMPLETED = "completed"
    MISSED = "missed"
    FAILED = "failed"
    INTERRUPTED = "interrupted"
    CANCELLED = "cancelled"


@dataclass(frozen=True, slots=True)
class Automation:
    automation_id: str
    kind: AutomationKind
    instruction: str
    status: AutomationStatus
    next_run_at: datetime | None
    created_at: datetime
    cron: str | None = None
    timezone: str | None = None
    room_id: str | None = None
    follow_up: str | None = None
    workspace: str | None = None


@dataclass(frozen=True, slots=True)
class TaskResult:
    text: str
    finished: bool


@with_config(
    json_schema_extra={
        "description": "Where a background task stands, for the user who asks about it."
    }
)
@dataclass(frozen=True, slots=True)
class TaskProgress:
    automation_id: str
    instruction: str
    status: AutomationStatus
    working_for_minutes: float | None = None
    steps: int = 0
    recent_tools: tuple[str, ...] = ()
    latest_note: str | None = None
    open_question: str | None = None


@dataclass(frozen=True, slots=True)
class AutomationRun:
    automation_id: str
    due_at: datetime
    started_at: datetime
    outcome: RunOutcome | None
    detail: str | None

from dataclasses import dataclass
from datetime import date, datetime, time
from enum import StrEnum


class AutomationKind(StrEnum):
    # Runs once in the current thread.
    REMINDER = "reminder"
    # Runs on a cron schedule, each time in a fresh session apart from the thread.
    ROUTINE = "routine"
    # Runs once right away, in a fresh session apart from the thread, while the
    # conversation that handed it off goes on.
    TASK = "task"
    # Wakes the user in the current thread on its alarm schedule.
    ALARM = "alarm"


class Weekday(StrEnum):
    # In the order of ``date.weekday()``.
    MONDAY = "monday"
    TUESDAY = "tuesday"
    WEDNESDAY = "wednesday"
    THURSDAY = "thursday"
    FRIDAY = "friday"
    SATURDAY = "saturday"
    SUNDAY = "sunday"


class DayPlan(StrEnum):
    # The alarm rings at another time that day, or on a day it usually does not.
    RING = "ring"
    # The alarm stays silent that day.
    OFF = "off"


@dataclass(frozen=True, slots=True)
class AlarmDay:
    """How an alarm departs from its schedule on a single date."""

    day: date
    plan: DayPlan
    # When the alarm rings that day; ``None`` when the plan is off.
    rings_at: time | None = None


@dataclass(frozen=True, slots=True)
class AlarmSchedule:
    time_of_day: time
    # The weekdays the alarm rings on every week; empty for a one-time alarm.
    days: tuple[Weekday, ...]
    # The date a one-time alarm rings on; ``None`` for a weekly alarm.
    once_on: date | None
    timezone: str
    # A disabled alarm keeps its schedule but does not ring.
    enabled: bool = True
    # Single dates that depart from the schedule, by date.
    exceptions: tuple[AlarmDay, ...] = ()


@dataclass(frozen=True, slots=True)
class Alarm:
    automation_id: str
    label: str | None
    # How the user wants to be woken, for example which lights and music to
    # use; ``None`` for a short spoken wake-up.
    wake_up: str | None
    schedule: AlarmSchedule
    room_id: str | None
    # ``None`` while the alarm is disabled or no coming day rings.
    next_ring_at: datetime | None


@dataclass(frozen=True, slots=True)
class PlannedRing:
    """When an alarm wakes the user on one of the coming days."""

    automation_id: str
    label: str | None
    day: date
    weekday: Weekday
    # ``None`` when the user switched the alarm off for this day.
    rings_at: time | None
    # Whether a change for this single day sets it.
    changed: bool


@dataclass(frozen=True, slots=True)
class AlarmOverview:
    alarms: tuple[Alarm, ...]
    # The rings of the coming days, in order.
    upcoming: tuple[PlannedRing, ...]


class AutomationStatus(StrEnum):
    SCHEDULED = "scheduled"
    # A background task is being worked on.
    RUNNING = "running"
    DONE = "done"
    MISSED = "missed"
    CANCELLED = "cancelled"
    # A background task ended without a result.
    FAILED = "failed"


class RunOutcome(StrEnum):
    COMPLETED = "completed"
    # The run was due while Cara was not running and too late to catch up.
    MISSED = "missed"
    FAILED = "failed"
    # Cara stopped during the run; it is not repeated.
    INTERRUPTED = "interrupted"
    # The user stopped a background task while it was running.
    CANCELLED = "cancelled"


@dataclass(frozen=True, slots=True)
class Automation:
    automation_id: str
    kind: AutomationKind
    instruction: str
    status: AutomationStatus
    # ``None`` once the automation will not run again.
    next_run_at: datetime | None
    created_at: datetime
    cron: str | None = None
    timezone: str | None = None
    room_id: str | None = None
    # What the user asked a finished background task next, until it has run.
    follow_up: str | None = None
    # The named workspace a background task works in.
    workspace: str | None = None


@dataclass(frozen=True, slots=True)
class TaskResult:
    text: str
    # False when the time limit cut the work short; the text then holds what
    # the task had found until then.
    finished: bool


@dataclass(frozen=True, slots=True)
class TaskProgress:
    """Where a background task stands, for the user who asks about it."""

    automation_id: str
    instruction: str
    status: AutomationStatus
    # How long the current run has been working; ``None`` unless it is running.
    working_for_minutes: float | None = None
    steps: int = 0
    # The latest actions, oldest first.
    recent_tools: tuple[str, ...] = ()
    # The latest thing the worker wrote, often what it is about to do next.
    latest_note: str | None = None
    # A question the worker is waiting for the user to answer.
    open_question: str | None = None


@dataclass(frozen=True, slots=True)
class AutomationRun:
    automation_id: str
    due_at: datetime
    started_at: datetime
    outcome: RunOutcome | None
    # The result of the routine or task, or the failure message.
    detail: str | None


@dataclass(frozen=True, slots=True)
class Notice:
    """Something a heartbeat check found that the user has not heard yet."""

    text: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class HeartbeatStatus:
    schedule: str
    timezone: str
    last_check_at: datetime | None
    next_check_at: datetime
    # ``None`` unless the user paused the checks until a time still ahead.
    paused_until: datetime | None

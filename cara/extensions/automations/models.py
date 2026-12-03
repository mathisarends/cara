from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum


class AutomationKind(StrEnum):
    # Runs once in the current thread.
    REMINDER = "reminder"
    # Runs on a cron schedule, each time in a fresh session apart from the thread.
    ROUTINE = "routine"
    # Runs once right away, in a fresh session apart from the thread, while the
    # conversation that handed it off goes on.
    TASK = "task"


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


@dataclass(frozen=True, slots=True)
class TaskProgress:
    """Where a background task stands, for the user who asks about it."""

    automation_id: str
    instruction: str
    status: AutomationStatus
    # How long the current run has been working; ``None`` unless it is running.
    working_for_minutes: float | None = None
    steps: int = 0
    # The tools of the latest calls, oldest first.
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

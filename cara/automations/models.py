from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from pydantic import with_config


class AutomationKind(StrEnum):
    REMINDER = "reminder"
    ROUTINE = "routine"
    TASK = "task"
    ALARM = "alarm"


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

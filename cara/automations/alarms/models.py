from dataclasses import dataclass
from datetime import date, datetime, time
from enum import StrEnum

from pydantic import with_config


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

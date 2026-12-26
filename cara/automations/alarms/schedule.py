from collections.abc import Iterable
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from .models import Alarm, AlarmDay, AlarmSchedule, DayPlan, PlannedRing, Weekday

_WEEK = tuple(Weekday)
_SEARCH_PAST_LAST_DATE = timedelta(days=7)


def clock_time(text: str) -> time:
    hours, separator, minutes = text.strip().partition(":")
    if not separator or not hours.isdigit() or not minutes.isdigit():
        raise ValueError(f"{text!r} is not a time of day such as 06:45")
    if len(minutes) != 2:
        raise ValueError(f"{text!r} is not a time of day such as 06:45")
    return time(int(hours), int(minutes))


def weekdays(days: Iterable[Weekday]) -> tuple[Weekday, ...]:
    distinct = set(days)
    return tuple(day for day in _WEEK if day in distinct)


def next_ring(schedule: AlarmSchedule, after: datetime) -> datetime | None:
    if not schedule.enabled:
        return None
    start = local_date(after, schedule.timezone)
    fixed_dates = [exception.day for exception in schedule.exceptions]
    if schedule.once_on is not None:
        fixed_dates.append(schedule.once_on)
    last = max([start, *fixed_dates]) + _SEARCH_PAST_LAST_DATE
    day = start
    while day <= last:
        rings_at = _ring_time(schedule, day)
        if rings_at is not None:
            moment = alarm_moment(day, rings_at, schedule.timezone)
            if moment > after:
                return moment
        day += timedelta(days=1)
    return None


def planned_rings(alarm: Alarm, now: datetime, days_ahead: int) -> list[PlannedRing]:
    schedule = alarm.schedule
    if not schedule.enabled:
        return []
    start = local_date(now, schedule.timezone)
    rings = []
    for offset in range(days_ahead):
        day = start + timedelta(days=offset)
        ring = _planned_ring(alarm, day, now)
        if ring is not None:
            rings.append(ring)
    return rings


def alarm_moment(day: date, time_of_day: time, timezone: str) -> datetime:
    zone = ZoneInfo(timezone)
    wall_clock = datetime.combine(day, time_of_day, tzinfo=zone)
    return wall_clock.astimezone(UTC).astimezone()


def local_date(moment: datetime, timezone: str) -> date:
    return moment.astimezone(ZoneInfo(timezone)).date()


def rings_regularly(schedule: AlarmSchedule, day: date) -> bool:
    if schedule.once_on is not None:
        return schedule.once_on == day
    return _weekday_of(day) in schedule.days


def exception_on(schedule: AlarmSchedule, day: date) -> AlarmDay | None:
    for exception in schedule.exceptions:
        if exception.day == day:
            return exception
    return None


def _planned_ring(alarm: Alarm, day: date, now: datetime) -> PlannedRing | None:
    schedule = alarm.schedule
    exception = exception_on(schedule, day)
    rings_at = _ring_time(schedule, day)
    if rings_at is None:
        switched_off = exception is not None and exception.plan is DayPlan.OFF
        if not (switched_off and rings_regularly(schedule, day)):
            return None
    elif alarm_moment(day, rings_at, schedule.timezone) <= now:
        return None
    return PlannedRing(
        automation_id=alarm.automation_id,
        label=alarm.label,
        day=day,
        weekday=_weekday_of(day),
        rings_at=rings_at,
        changed=exception is not None,
    )


def _ring_time(schedule: AlarmSchedule, day: date) -> time | None:
    if not schedule.enabled:
        return None
    exception = exception_on(schedule, day)
    if exception is not None:
        return exception.rings_at
    if rings_regularly(schedule, day):
        return schedule.time_of_day
    return None


def _weekday_of(day: date) -> Weekday:
    return _WEEK[day.weekday()]

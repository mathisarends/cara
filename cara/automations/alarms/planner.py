from collections.abc import Callable
from dataclasses import replace
from datetime import date, datetime, time, timedelta
from typing import Protocol

from tzlocal import get_localzone_name

from .models import Alarm, AlarmDay, AlarmOverview, AlarmSchedule, DayPlan, Weekday
from .schedule import (
    alarm_moment,
    exception_on,
    local_date,
    planned_rings,
    rings_regularly,
    weekdays,
)


class _AlarmStore(Protocol):
    async def add_alarm(
        self,
        schedule: AlarmSchedule,
        *,
        label: str | None,
        wake_up: str | None,
        room_id: str | None,
        now: datetime,
    ) -> Alarm: ...

    async def alarm(self, alarm_id: str) -> Alarm | None: ...

    async def alarms(self) -> list[Alarm]: ...

    async def clear_alarm_day(
        self, alarm_id: str, day: date, now: datetime
    ) -> Alarm | None: ...

    async def plan_alarm_day(
        self, alarm_id: str, change: AlarmDay, now: datetime
    ) -> Alarm | None: ...

    async def update_alarm(self, alarm: Alarm, *, now: datetime) -> Alarm | None: ...


class AlarmPlanner:
    def __init__(
        self,
        alarm_store: _AlarmStore,
        notify_schedule_changed: Callable[[], None],
    ) -> None:
        self._alarm_store = alarm_store
        self._notify_schedule_changed = notify_schedule_changed

    async def plan_alarm_day(
        self,
        day: date,
        plan: DayPlan | None,
        *,
        rings_at: time | None = None,
        alarm_id: str | None = None,
        room_id: str | None = None,
    ) -> Alarm:
        now = datetime.now().astimezone()
        if plan is DayPlan.RING and rings_at is None:
            raise ValueError("Give the time to ring at that day")
        if plan is not DayPlan.RING and rings_at is not None:
            raise ValueError("Give a time only to ring at it")
        if alarm_id is None:
            planned = await self._alarms_planned_on(day, plan)
            if not planned and plan is DayPlan.RING:
                assert rings_at is not None
                return await self.add_alarm(rings_at, once_on=day, room_id=room_id)
            alarm = _only_alarm(planned, day)
        else:
            alarm = await self._alarm(alarm_id)
        timezone = alarm.schedule.timezone
        if day < local_date(now, timezone):
            raise ValueError(f"{day.isoformat()} has passed")
        if rings_at is not None and alarm_moment(day, rings_at, timezone) <= now:
            raise ValueError(f"{day.isoformat()} {rings_at:%H:%M} has already passed")
        if plan is None:
            changed = await self._alarm_store.clear_alarm_day(
                alarm.automation_id, day, now
            )
        else:
            change = AlarmDay(day, plan, rings_at)
            changed = await self._alarm_store.plan_alarm_day(
                alarm.automation_id, change, now
            )
        if changed is None:
            raise ValueError(f"No alarm has the ID {alarm.automation_id}")
        self._notify_schedule_changed()
        return changed

    async def add_alarm(
        self,
        time_of_day: time,
        *,
        days: tuple[Weekday, ...] = (),
        once_on: date | None = None,
        label: str | None = None,
        wake_up: str | None = None,
        room_id: str | None = None,
    ) -> Alarm:
        if days and once_on is not None:
            raise ValueError("Give either days or a date, not both")
        timezone = get_localzone_name()
        now = datetime.now().astimezone()
        if not days and once_on is None:
            once_on = local_date(now, timezone)
            if alarm_moment(once_on, time_of_day, timezone) <= now:
                once_on += timedelta(days=1)
        schedule = AlarmSchedule(time_of_day, weekdays(days), once_on, timezone)
        _require_future(schedule, now)
        alarm = await self._alarm_store.add_alarm(
            schedule, label=label, wake_up=wake_up, room_id=room_id, now=now
        )
        self._notify_schedule_changed()
        return alarm

    async def change_alarm(
        self,
        alarm_id: str,
        *,
        time_of_day: time | None = None,
        days: tuple[Weekday, ...] = (),
        once_on: date | None = None,
        label: str | None = None,
        wake_up: str | None = None,
        enabled: bool | None = None,
        room_id: str | None = None,
    ) -> Alarm:
        if days and once_on is not None:
            raise ValueError("Give either days or a date, not both")
        alarm = await self._alarm(alarm_id)
        schedule = alarm.schedule
        if days:
            schedule = replace(schedule, days=weekdays(days), once_on=None)
        if once_on is not None:
            schedule = replace(schedule, days=(), once_on=once_on)
        if time_of_day is not None:
            schedule = replace(schedule, time_of_day=time_of_day)
        if enabled is not None:
            schedule = replace(schedule, enabled=enabled)
        now = datetime.now().astimezone()
        _require_future(schedule, now)
        updated = replace(
            alarm,
            schedule=schedule,
            label=alarm.label if label is None else label,
            wake_up=alarm.wake_up if wake_up is None else wake_up,
            room_id=alarm.room_id if room_id is None else room_id,
        )
        changed = await self._alarm_store.update_alarm(updated, now=now)
        if changed is None:
            raise ValueError(f"No alarm has the ID {alarm_id}")
        self._notify_schedule_changed()
        return changed

    async def alarm_overview(self, days_ahead: int) -> AlarmOverview:
        alarms = await self._alarm_store.alarms()
        now = datetime.now().astimezone()
        upcoming = []
        for alarm in alarms:
            rings = planned_rings(alarm, now, days_ahead)
            upcoming.extend(rings)
        upcoming.sort(key=lambda ring: (ring.day, ring.rings_at or time.min))
        return AlarmOverview(tuple(alarms), tuple(upcoming))

    async def _alarm(self, alarm_id: str) -> Alarm:
        alarm = await self._alarm_store.alarm(alarm_id)
        if alarm is None:
            raise ValueError(f"No alarm has the ID {alarm_id}")
        return alarm

    async def _alarms_planned_on(self, day: date, plan: DayPlan | None) -> list[Alarm]:
        planned = []
        for alarm in await self._alarm_store.alarms():
            schedule = alarm.schedule
            changed = exception_on(schedule, day) is not None
            regular = schedule.enabled and rings_regularly(schedule, day)
            if changed or (plan is not None and regular):
                planned.append(alarm)
        return planned


def _require_future(schedule: AlarmSchedule, now: datetime) -> None:
    if schedule.once_on is None:
        return
    moment = alarm_moment(schedule.once_on, schedule.time_of_day, schedule.timezone)
    if moment <= now:
        raise ValueError(f"{moment:%Y-%m-%d %H:%M} has already passed")


def _only_alarm(planned: list[Alarm], day: date) -> Alarm:
    match planned:
        case [alarm]:
            return alarm
        case []:
            raise ValueError(f"No alarm is planned for {day.isoformat()}")
        case _:
            candidates = ", ".join(
                f"{alarm.automation_id} ({alarm.label or 'no label'}, "
                f"{alarm.schedule.time_of_day:%H:%M})"
                for alarm in planned
            )
            raise ValueError(
                f"Several alarms are planned for {day.isoformat()}: {candidates}. "
                "Give the alarm_id of the one to change"
            )

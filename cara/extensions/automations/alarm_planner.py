from collections.abc import Callable
from dataclasses import replace
from datetime import date, datetime, time, timedelta

from tzlocal import get_localzone_name

from .alarms import (
    alarm_moment,
    exception_on,
    local_date,
    planned_rings,
    rings_regularly,
    weekdays,
)
from .models import Alarm, AlarmDay, AlarmOverview, AlarmSchedule, DayPlan, Weekday
from .store import AutomationStore


class AlarmPlanner:
    """Edit wake-up schedules and notify the scheduler after committing changes."""

    def __init__(
        self,
        automation_store: AutomationStore,
        notify_schedule_changed: Callable[[], None],
    ) -> None:
        self._automation_store = automation_store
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
        """Change when the user is woken on ``day``, leaving the schedules as they are.

        ``plan`` ``None`` lets the alarm ring as its schedule says again.
        Without ``alarm_id`` the change applies to the one alarm planned for
        that day; ringing on a day without one sets a one-time alarm. Raises
        ``ValueError`` when the change does not fit.
        """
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
            changed = await self._automation_store.clear_alarm_day(
                alarm.automation_id, day, now
            )
        else:
            change = AlarmDay(day, plan, rings_at)
            changed = await self._automation_store.plan_alarm_day(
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
        """Set an alarm that rings on ``days`` every week, or else once.

        A one-time alarm rings on ``once_on``, or else the next time the clock
        shows ``time_of_day``. Raises ``ValueError`` for a time that has passed.
        """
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
        alarm = await self._automation_store.add_alarm(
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
        """Change an alarm for good; what is ``None`` or empty stays as it is.

        ``days`` makes the alarm weekly and ``once_on`` makes it ring once.
        Raises ``ValueError`` for an unknown alarm or a time that has passed.
        """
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
        changed = await self._automation_store.update_alarm(
            alarm_id,
            schedule,
            label=alarm.label if label is None else label,
            wake_up=alarm.wake_up if wake_up is None else wake_up,
            room_id=alarm.room_id if room_id is None else room_id,
            now=now,
        )
        if changed is None:
            raise ValueError(f"No alarm has the ID {alarm_id}")
        self._notify_schedule_changed()
        return changed

    async def alarm_overview(self, days_ahead: int) -> AlarmOverview:
        """The alarms and when they ring over the next ``days_ahead`` days."""
        alarms = await self._automation_store.alarms()
        now = datetime.now().astimezone()
        upcoming = []
        for alarm in alarms:
            rings = planned_rings(alarm, now, days_ahead)
            upcoming.extend(rings)
        upcoming.sort(key=lambda ring: (ring.day, ring.rings_at or time.min))
        return AlarmOverview(tuple(alarms), tuple(upcoming))

    async def _alarm(self, alarm_id: str) -> Alarm:
        alarm = await self._automation_store.alarm(alarm_id)
        if alarm is None:
            raise ValueError(f"No alarm has the ID {alarm_id}")
        return alarm

    async def _alarms_planned_on(self, day: date, plan: DayPlan | None) -> list[Alarm]:
        # Undoing a change concerns the alarms changed that day; any other
        # change concerns the alarms that would ring or were changed that day.
        planned = []
        for alarm in await self._automation_store.alarms():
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

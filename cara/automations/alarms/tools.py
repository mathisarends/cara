from datetime import date
from typing import Annotated, Literal

from harnessed import Plugin, needs, tool
from harnessed.tools import ToolError
from pydantic import Field

from cara.automations.tool_arguments import destination_room
from cara.situation import RoomRouting

from .models import (
    Alarm,
    AlarmOverview,
    DayPlan,
    Weekday,
)
from .planner import AlarmPlanner
from .schedule import clock_time

_ALARM_INSTRUCTIONS = (
    "Use these tools for Cara's own alarms. For alarms managed by an external "
    "service, use that service's tools. Never silently replace an external "
    "alarm with a local one. Use set_alarm for alarms that wake the "
    "user, such as every weekday at 6:45, and to change one for good. Use "
    "set_alarm_for_day when only one day differs, such as no alarm tomorrow "
    "or 6:00 instead of 6:45 on Friday. When the user asks when they will be "
    "woken, use list_alarms. Tell the user when the alarm rings next. Put how "
    "they want to be woken, such as lights that brighten slowly or quiet "
    "music, and the skills or commands for it, in wake_up. When a ringing "
    "alarm is enough for today, stop what you started for it; to stay silent "
    "on a coming day, use set_alarm_for_day."
)
_PLANS = {"ring": DayPlan.RING, "off": DayPlan.OFF, "usual": None}


class AlarmTools(Plugin):
    _alarm_planner = needs(AlarmPlanner)

    def __init__(self, room_routing: RoomRouting | None = None) -> None:
        super().__init__()
        self._room_routing = room_routing

    def instructions(self) -> str:
        return _ALARM_INSTRUCTIONS

    @tool(
        description=(
            "Set a new alarm, or with alarm_id change an alarm for good.\n\n"
            "time is the local time of day, such as 06:45. With days the alarm "
            "rings on those weekdays every week; without days it rings once, on "
            "date (an ISO date such as 2026-12-05) or else the next time the clock "
            "shows time. wake_up says how to wake the user, such as which lights, "
            "skills or music to use; without it you wake them with a few spoken "
            "words. When changing an alarm, give only what changes: days makes it "
            "weekly, date makes it ring once, and enabled false keeps it without "
            "ringing until it is enabled again. Delete an alarm with "
            "cancel_automation."
        )
    )
    async def set_alarm(
        self,
        time: str | None = None,
        days: list[Weekday] | None = None,
        date: str | None = None,
        *,
        label: str | None = None,
        wake_up: str | None = None,
        enabled: bool | None = None,
        room_id: str | None = None,
        alarm_id: str | None = None,
    ) -> Alarm:
        try:
            time_of_day = None if time is None else clock_time(time)
            once_on = None if date is None else _parse_date(date)
            alarm_days = () if days is None else tuple(days)
            if room_id is not None or alarm_id is None:
                room_id = destination_room(self._room_routing, room_id)
            if alarm_id is not None:
                return await self._alarm_planner.change_alarm(
                    alarm_id,
                    time_of_day=time_of_day,
                    days=alarm_days,
                    once_on=once_on,
                    label=label,
                    wake_up=wake_up,
                    enabled=enabled,
                    room_id=room_id,
                )
            if time_of_day is None:
                raise ToolError("A new alarm needs a time")
            if enabled is False:
                raise ToolError("A new alarm starts enabled")
            return await self._alarm_planner.add_alarm(
                time_of_day,
                days=alarm_days,
                once_on=once_on,
                label=label,
                wake_up=wake_up,
                room_id=room_id,
            )
        except ValueError as error:
            raise ToolError(str(error)) from error

    @tool(
        description=(
            "Change when the user is woken on one date, leaving the alarms as they "
            "are.\n\n"
            "date is an ISO date such as 2026-12-05. plan ring wakes the user at "
            "time that day, off lets them sleep, and usual undoes an earlier "
            "change for that day. Give alarm_id only when several alarms are "
            "planned for the day. ring on a day without an alarm sets a one-time "
            "alarm."
        )
    )
    async def set_alarm_for_day(
        self,
        date: str,
        plan: Literal["ring", "off", "usual"],
        time: str | None = None,
        *,
        alarm_id: str | None = None,
    ) -> Alarm:
        try:
            day = _parse_date(date)
            rings_at = None if time is None else clock_time(time)
            room_id = destination_room(self._room_routing, None)
            return await self._alarm_planner.plan_alarm_day(
                day,
                _PLANS[plan],
                rings_at=rings_at,
                alarm_id=alarm_id,
                room_id=room_id,
            )
        except ValueError as error:
            raise ToolError(str(error)) from error

    @tool(
        description=(
            "List the alarms and when each of the coming days_ahead days wakes the "
            "user.\n\n"
            "upcoming shows every ring in order; a day switched off has no time, "
            "and changed marks a day that differs from its alarm's schedule."
        ),
        readonly=True,
    )
    async def list_alarms(
        self, days_ahead: Annotated[int, Field(ge=1, le=31)] = 7
    ) -> AlarmOverview:
        return await self._alarm_planner.alarm_overview(days_ahead)


def _parse_date(text: str) -> date:
    try:
        return date.fromisoformat(text)
    except ValueError as error:
        raise ValueError(f"{text!r} is not an ISO date such as 2026-12-05") from error

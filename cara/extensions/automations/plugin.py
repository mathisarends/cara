import asyncio
import logging
from datetime import datetime, timedelta
from typing import Annotated

from harnessed import Plugin, PluginScope, SystemPrompt, needs, tool
from harnessed.tools import ToolError
from pydantic import Field

from cara.agent import IsolatedTurns, ProactivePrompts
from cara.extensions.automations.models import Automation, AutomationStatus
from cara.extensions.automations.scheduler import Scheduler
from cara.situation.rooms import VOICE_ORIGIN, RoomRouting

logger = logging.getLogger(__name__)

_INSTRUCTIONS = (
    "You can schedule automations. Use remind when the user wants to be "
    "reminded of something once, and schedule_routine for something that "
    "should happen repeatedly, such as a morning briefing. Tell the user the "
    "time the tool resolved. A message that starts with [Automation] comes "
    "from your scheduler, not from the user: follow it, and do not thank the "
    "user for it."
)


class AutomationTools(Plugin):
    """Let Cara schedule, list and cancel reminders and routines."""

    def __init__(
        self, scheduler: Scheduler, room_routing: RoomRouting | None = None
    ) -> None:
        super().__init__()
        self._scheduler = scheduler
        self._room_routing = room_routing

    def instructions(self) -> SystemPrompt:
        return SystemPrompt(_INSTRUCTIONS)

    @tool
    async def remind(
        self,
        message: str,
        in_minutes: Annotated[float, Field(gt=0)] | None = None,
        at: str | None = None,
        room_id: str | None = None,
    ) -> Automation:
        """Remind the user of message once, in in_minutes or at a local time.

        Give exactly one of in_minutes and at. at is an ISO 8601 date and time
        such as 2026-12-03T07:30; without an offset it is the device's local
        time. When the reminder is due, you tell the user in the current thread.
        """
        due_at = _resolve_time(in_minutes, at)
        destination = self._destination(room_id)
        return await self._scheduler.remind(message, due_at, room_id=destination)

    @tool
    async def schedule_routine(
        self,
        instruction: str,
        cron: str,
        timezone: str | None = None,
        room_id: str | None = None,
    ) -> Automation:
        """Carry out instruction repeatedly on a cron schedule.

        cron has five fields: minute, hour, day of month, month and weekday,
        for example "30 7 * * 1-5" for weekdays at 7:30. timezone is an IANA
        name and defaults to the device's. Each run is a separate background
        turn with your tools; afterwards you tell the user its result.
        """
        try:
            destination = self._destination(room_id)
            return await self._scheduler.add_routine(
                instruction, cron, timezone, room_id=destination
            )
        except ValueError as error:
            raise ToolError(str(error)) from error

    @tool(readonly=True)
    async def list_automations(
        self, include_finished: bool = False
    ) -> list[Automation]:
        """List scheduled reminders and routines, soonest first."""
        return await self._scheduler.automations(include_finished=include_finished)

    @tool
    async def cancel_automation(self, automation_id: str) -> Automation:
        """Cancel a scheduled reminder or routine."""
        automation = await self._scheduler.cancel(automation_id)
        if automation is None:
            raise ToolError(f"No automation has the ID {automation_id}")
        if automation.status is not AutomationStatus.CANCELLED:
            raise ToolError(
                f"Automation {automation_id} has already finished "
                f"({automation.status}), so there is nothing to cancel"
            )
        return automation

    def _destination(self, room_id: str | None) -> str | None:
        origin = VOICE_ORIGIN.get()
        if room_id is None:
            return origin.room_id if origin is not None else None
        if self._room_routing is None:
            raise ToolError("No rooms are configured")
        try:
            self._room_routing.speech_output(room_id)
        except ValueError as error:
            raise ToolError(str(error)) from error
        return room_id


class Automations(Plugin):
    """Carry out due automations for as long as the agent runs."""

    _proactive_prompts = needs(ProactivePrompts)
    _isolated_turns = needs(IsolatedTurns)

    def __init__(self, scheduler: Scheduler) -> None:
        super().__init__()
        self._scheduler = scheduler

    async def setup(self, scope: PluginScope) -> None:
        await scope.enter(self._scheduler)
        runner = self._scheduler.run(self._proactive_prompts, self._isolated_turns)
        task = asyncio.create_task(runner, name="automations")
        task.add_done_callback(_report_failure)
        scope.effect(lambda: _stop(task))


def _resolve_time(in_minutes: float | None, at: str | None) -> datetime:
    now = datetime.now().astimezone()
    match in_minutes, at:
        case float() | int() as minutes, None:
            return now + timedelta(minutes=minutes)
        case None, str() as moment:
            try:
                due_at = datetime.fromisoformat(moment).astimezone()
            except ValueError as error:
                raise ToolError(
                    f"{moment!r} is not an ISO 8601 date and time"
                ) from error
            if due_at <= now:
                raise ToolError(f"{due_at.isoformat()} has already passed")
            return due_at
        case _:
            raise ToolError("Give exactly one of in_minutes and at")


async def _stop(task: asyncio.Task[None]) -> None:
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


def _report_failure(task: asyncio.Task[None]) -> None:
    if not task.cancelled() and (error := task.exception()) is not None:
        logger.error("The automation scheduler stopped", exc_info=error)

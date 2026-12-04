import asyncio
import logging
from datetime import date, datetime, timedelta
from typing import Annotated, Literal

from harnessed import (
    Inject,
    Plugin,
    PluginScope,
    SystemPrompt,
    ToolContext,
    hook,
    needs,
    tool,
)
from harnessed.hooks import Next, PreStep, StepDecision
from harnessed.models import UserMessage
from harnessed.tools import ToolError
from pydantic import Field

from cara.agent import ISOLATED_TURN, BackgroundWork, IsolatedTurns, ProactivePrompts
from cara.situation import VOICE_ORIGIN, RoomRouting

from .alarms import clock_time
from .heartbeat import Heartbeat
from .models import (
    Alarm,
    AlarmOverview,
    Automation,
    AutomationStatus,
    DayPlan,
    HeartbeatStatus,
    Notice,
    TaskProgress,
    Weekday,
)
from .scheduler import Scheduler

logger = logging.getLogger(__name__)

# ask_user waits at most task_question_wait_minutes, which stays below this.
_ASK_USER_TIMEOUT_SECONDS = 3600.0

_INSTRUCTIONS = (
    "You can schedule automations. Use remind when the user wants to be "
    "reminded of something once, and schedule_routine for something that "
    "should happen repeatedly, such as a morning briefing. Tell the user the "
    "time the tool resolved. Use start_background_task for work that takes "
    "longer than the user should wait in a conversation, such as thorough "
    "research or comparing many sources, and whenever the user asks you to "
    "look into something and get back to them. Answer the rest of the request "
    "right away and say that you will report back; do not wait for the task. "
    "When the user changes, answers or follows up on a background task, pass "
    "their words on with message_background_task; a follow-up on a finished "
    "task continues with what it already found. When they ask how far a task "
    "is, use background_task_progress. "
    "A message that starts with [Automation] comes from your scheduler, not "
    "from the user: follow it, and do not thank the user for it."
)
_ALARM_INSTRUCTIONS = (
    "You are the user's alarm clock. Use set_alarm for alarms that wake the "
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
_ASK_USER_ANSWERED = "The user answered: {answer}"
_ASK_USER_UNANSWERED = (
    "The user has not answered. Go on with your best assumption and name it "
    "in your result. If they answer later, the answer reaches you as a message."
)
_HEARTBEAT_INSTRUCTIONS = (
    "On a regular schedule you run a silent check in the background that "
    "works through HEARTBEAT.md in your workspace and looks at reminders and "
    "routines that went wrong. Add a line to HEARTBEAT.md when you promise to "
    "follow up on something, or when the user asks you to keep an eye on "
    "something without a fixed time: what to check, how, and until when. For "
    "a fixed time, use remind instead. The check never speaks. What it finds "
    "reaches you as a <heartbeat_notice> message, which does not come from the "
    "user. Mention a notice briefly once you have answered what the user said; "
    "skip it if it no longer matters. A message that starts with [Heartbeat] "
    "is that check. Use pause_heartbeat when the user wants no checks for a "
    "while."
)


class AutomationTools(Plugin):
    """Let Cara schedule reminders and routines and hand off background tasks."""

    _scheduler = needs(Scheduler)

    def __init__(self, room_routing: RoomRouting | None = None) -> None:
        super().__init__()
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
        turn with your tools; afterwards you tell the user its result. A run
        cannot ask the user anything, so settle open details such as the place
        first and write them into instruction.
        """
        try:
            destination = self._destination(room_id)
            return await self._scheduler.add_routine(
                instruction, cron, timezone, room_id=destination
            )
        except ValueError as error:
            raise ToolError(str(error)) from error

    @tool
    async def start_background_task(
        self, task: str, room_id: str | None = None
    ) -> Automation:
        """Hand task to a background worker and return at once.

        The worker starts right away and knows nothing of this conversation.
        Write task as a complete brief: what to find out or do, what you
        already know, and what the result should contain. The worker has your
        tools for research and the workspace, but it cannot speak or schedule
        anything; it can ask the user a question through you. When it is done,
        you tell the user its result in the current thread. The returned ID is
        for message_background_task, background_task_progress and
        cancel_automation.
        """
        if not task.strip():
            raise ToolError("A background task needs a task")
        try:
            destination = self._destination(room_id)
            return await self._scheduler.start_task(task, room_id=destination)
        except ValueError as error:
            raise ToolError(str(error)) from error

    @tool
    async def message_background_task(
        self, automation_id: str, message: str
    ) -> Automation:
        """Pass what the user said to a background task.

        While the task runs, message changes its work or answers the question
        it asked. Once it has finished, message is a follow-up: the task works
        on it with everything it found before and reports again. Pass the
        user's words with what they refer to, since the task does not hear
        this conversation.
        """
        if not message.strip():
            raise ToolError("A message to a background task needs text")
        try:
            return await self._scheduler.tell(automation_id, message)
        except ValueError as error:
            raise ToolError(str(error)) from error

    @tool(readonly=True)
    async def background_task_progress(self, automation_id: str) -> TaskProgress:
        """Show how far a background task is: its steps, latest tools and note, and an open question."""
        progress = await self._scheduler.progress(automation_id)
        if progress is None:
            raise ToolError(f"No background task has the ID {automation_id}")
        return progress

    @tool(readonly=True)
    async def list_automations(
        self, include_finished: bool = False
    ) -> list[Automation]:
        """List scheduled reminders, routines and alarms and running background tasks."""
        return await self._scheduler.automations(include_finished=include_finished)

    @tool
    async def cancel_automation(self, automation_id: str) -> Automation:
        """Cancel a scheduled reminder, routine or alarm, or stop a running background task."""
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
        return _destination(self._room_routing, room_id)


class AlarmTools(Plugin):
    """Let Cara wake the user on alarm schedules they can change day by day."""

    _scheduler = needs(Scheduler)

    def __init__(self, room_routing: RoomRouting | None = None) -> None:
        super().__init__()
        self._room_routing = room_routing

    def instructions(self) -> SystemPrompt:
        return SystemPrompt(_ALARM_INSTRUCTIONS)

    @tool
    async def set_alarm(
        self,
        time: str | None = None,
        days: list[Weekday] | None = None,
        date: str | None = None,
        label: str | None = None,
        wake_up: str | None = None,
        *,
        enabled: bool | None = None,
        room_id: str | None = None,
        alarm_id: str | None = None,
    ) -> Alarm:
        """Set a new alarm, or with alarm_id change an alarm for good.

        time is the local time of day, such as 06:45. With days the alarm
        rings on those weekdays every week; without days it rings once, on
        date (an ISO date such as 2026-12-05) or else the next time the clock
        shows time. wake_up says how to wake the user, such as which lights,
        skills or music to use; without it you wake them with a few spoken
        words. When changing an alarm, give only what changes: days makes it
        weekly, date makes it ring once, and enabled false keeps it without
        ringing until it is enabled again. Delete an alarm with
        cancel_automation.
        """
        try:
            time_of_day = None if time is None else clock_time(time)
            once_on = None if date is None else _parse_date(date)
            alarm_days = () if days is None else tuple(days)
            if room_id is not None or alarm_id is None:
                room_id = _destination(self._room_routing, room_id)
            if alarm_id is not None:
                return await self._scheduler.change_alarm(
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
            return await self._scheduler.add_alarm(
                time_of_day,
                days=alarm_days,
                once_on=once_on,
                label=label,
                wake_up=wake_up,
                room_id=room_id,
            )
        except ValueError as error:
            raise ToolError(str(error)) from error

    @tool
    async def set_alarm_for_day(
        self,
        date: str,
        plan: Literal["ring", "off", "usual"],
        time: str | None = None,
        alarm_id: str | None = None,
    ) -> Alarm:
        """Change when the user is woken on one date, leaving the alarms as they are.

        date is an ISO date such as 2026-12-05. plan ring wakes the user at
        time that day, off lets them sleep, and usual undoes an earlier change
        for that day. Give alarm_id only when several alarms are planned for
        the day. ring on a day without an alarm sets a one-time alarm.
        """
        try:
            day = _parse_date(date)
            rings_at = None if time is None else clock_time(time)
            room_id = _destination(self._room_routing, None)
            return await self._scheduler.plan_alarm_day(
                day,
                _PLANS[plan],
                rings_at=rings_at,
                alarm_id=alarm_id,
                room_id=room_id,
            )
        except ValueError as error:
            raise ToolError(str(error)) from error

    @tool(readonly=True)
    async def list_alarms(
        self, days_ahead: Annotated[int, Field(ge=1, le=31)] = 7
    ) -> AlarmOverview:
        """List the alarms and when each of the coming days_ahead days wakes the user.

        upcoming shows every ring in order; a day switched off has no time,
        and changed marks a day that differs from its alarm's schedule.
        """
        return await self._scheduler.alarm_overview(days_ahead)


class TaskQuestions(Plugin):
    """Let a background task ask the user a question through Cara."""

    _scheduler = needs(Scheduler)

    @tool(timeout_seconds=_ASK_USER_TIMEOUT_SECONDS)
    async def ask_user(self, question: str, *, context: Inject[ToolContext]) -> str:
        """Ask the user a question and wait for the answer.

        Ask only when the result depends on a decision that only the user can
        make, such as a budget or a preference, and ask one short question
        that can be answered in a few words. Cara asks it aloud once nobody is
        speaking, so the answer can take minutes.
        """
        if not question.strip():
            raise ToolError("ask_user needs a question")
        try:
            answer = await self._scheduler.ask_user(context.log.id, question)
        except ValueError as error:
            raise ToolError(str(error)) from error
        if answer is None:
            return _ASK_USER_UNANSWERED
        return _ASK_USER_ANSWERED.format(answer=answer)


class HeartbeatTools(Plugin):
    """Let Cara pause her scheduled checks and hear what they found."""

    _heartbeat = needs(Heartbeat)

    def instructions(self) -> SystemPrompt:
        return SystemPrompt(_HEARTBEAT_INSTRUCTIONS)

    @hook(PreStep)
    async def _show_notices(
        self, event: PreStep, next_: Next[StepDecision]
    ) -> StepDecision:
        # A background turn would take the notices before the user hears them.
        if not ISOLATED_TURN.get():
            notices = await self._heartbeat.take_notices()
            if notices:
                # One message per step: a newer observation from the same
                # source replaces one the model has not seen yet.
                message = _notices_message(notices)
                event.session.observe(message, source="heartbeat_notices")
        return await next_()

    @tool(readonly=True)
    async def heartbeat_status(self) -> HeartbeatStatus:
        """Show when your last and next check are and whether checks are paused."""
        return self._heartbeat.status()

    @tool
    async def pause_heartbeat(
        self,
        for_minutes: Annotated[float, Field(gt=0)] | None = None,
        until: str | None = None,
    ) -> HeartbeatStatus:
        """Skip your scheduled checks for for_minutes or until a local time.

        Give exactly one of for_minutes and until. until is an ISO 8601 date
        and time such as 2026-12-03T07:30; without an offset it is the
        device's local time.
        """
        paused_until = _resolve_time(
            for_minutes, until, parameters="for_minutes and until"
        )
        return self._heartbeat.pause(paused_until)

    @tool
    async def resume_heartbeat(self) -> HeartbeatStatus:
        """Run your scheduled checks again after a pause."""
        return self._heartbeat.resume()


class Automations(Plugin):
    """Carry out due automations and heartbeat checks for as long as the agent runs.

    It provides the ``Scheduler``, and the ``Heartbeat`` when there is one, to
    the plugins that schedule and inspect them.
    """

    _proactive_prompts = needs(ProactivePrompts)
    _isolated_turns = needs(IsolatedTurns)
    _background_work = needs(BackgroundWork)

    def __init__(
        self, scheduler: Scheduler, heartbeat: Heartbeat | None = None
    ) -> None:
        super().__init__()
        self._scheduler = scheduler
        self._heartbeat = heartbeat

    async def setup(self, scope: PluginScope) -> None:
        await scope.enter(self._scheduler)
        scope.provide(Scheduler, self._scheduler)
        if self._heartbeat is not None:
            scope.provide(Heartbeat, self._heartbeat)
        runner = self._scheduler.run(
            self._proactive_prompts, self._isolated_turns, self._background_work
        )
        task = asyncio.create_task(runner, name="automations")
        task.add_done_callback(_report_failure)
        scope.effect(lambda: _stop(task))
        if self._heartbeat is not None:
            checks = self._heartbeat.run(self._isolated_turns)
            heartbeat_task = asyncio.create_task(checks, name="heartbeat")
            heartbeat_task.add_done_callback(_report_failure)
            scope.effect(lambda: _stop(heartbeat_task))


def _notices_message(notices: list[Notice]) -> UserMessage:
    tags = []
    for notice in notices:
        found_at = notice.created_at.strftime("%Y-%m-%d %H:%M")
        tag = f'<heartbeat_notice found="{found_at}">{notice.text}</heartbeat_notice>'
        tags.append(tag)
    text = "\n".join(tags)
    return UserMessage(text)


def _destination(room_routing: RoomRouting | None, room_id: str | None) -> str | None:
    origin = VOICE_ORIGIN.get()
    if room_id is None:
        return origin.room_id if origin is not None else None
    if room_routing is None:
        raise ToolError("No rooms are configured")
    try:
        room_routing.speech_output(room_id)
    except ValueError as error:
        raise ToolError(str(error)) from error
    return room_id


def _parse_date(text: str) -> date:
    try:
        return date.fromisoformat(text)
    except ValueError as error:
        raise ValueError(f"{text!r} is not an ISO date such as 2026-12-05") from error


def _resolve_time(
    in_minutes: float | None,
    at: str | None,
    *,
    parameters: str = "in_minutes and at",
) -> datetime:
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
            raise ToolError(f"Give exactly one of {parameters}")


async def _stop(task: asyncio.Task[None]) -> None:
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


def _report_failure(task: asyncio.Task[None]) -> None:
    if not task.cancelled() and (error := task.exception()) is not None:
        logger.error("The automation scheduler stopped", exc_info=error)

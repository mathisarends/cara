import asyncio
import logging
from contextlib import AsyncExitStack
from datetime import datetime, timedelta
from types import TracebackType
from typing import Self
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from croniter import croniter
from tzlocal import get_localzone_name

from cara.agent import IsolatedTurns, ProactivePrompts, PromptActivation
from cara.tasks import TaskWorkers

from .alarm_planner import AlarmPlanner
from .background_tasks import BackgroundTasks
from .models import Automation, AutomationKind, AutomationStatus, RunOutcome
from .prompts import (
    alarm_prompt,
    reminder_prompt,
    routine_failure,
    routine_prompt,
    routine_report,
)
from .settings import AutomationSettings
from .store import AutomationStore

logger = logging.getLogger(__name__)

# The loop also wakes at this interval, so a changed system clock or a
# resumed machine delays a run by at most this long.
_CLOCK_CHANGE_CHECK_SECONDS = 60.0
# A routine run this late is skipped; a reminder this late mentions the delay.
_ON_TIME_TOLERANCE = timedelta(minutes=5)
# An alarm that fell due while Cara was not running still wakes the user this
# late; after that the moment to wake them has passed.
_ALARM_CATCH_UP = timedelta(minutes=30)


class Scheduler:
    """Run due automations and own the store and worker lifetimes.

    Changes to schedules wake the loop. Each claimed run executes in the
    loop's task group so shutdown finishes before the store closes.
    """

    def __init__(
        self,
        automation_store: AutomationStore,
        settings: AutomationSettings | None = None,
        *,
        task_workers: TaskWorkers | None = None,
    ) -> None:
        self._automation_store = automation_store
        if settings is None:
            settings = AutomationSettings()
        self._settings = settings
        self._task_workers = task_workers
        self._changed = asyncio.Event()
        self._resources = AsyncExitStack()
        self._alarm_planner = AlarmPlanner(automation_store, self._changed.set)
        self._background_tasks = BackgroundTasks(
            automation_store, settings, task_workers, self._changed.set
        )

    async def __aenter__(self) -> Self:
        await self._resources.enter_async_context(self._automation_store)
        if self._task_workers is not None:
            await self._resources.enter_async_context(
                self._task_workers  # ty: ignore[invalid-argument-type] -- ty cannot match a protocol whose __aenter__ returns Self
            )
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self._resources.aclose()

    @property
    def alarm_planner(self) -> AlarmPlanner:
        return self._alarm_planner

    @property
    def background_tasks(self) -> BackgroundTasks:
        return self._background_tasks

    async def remind(
        self, message: str, at: datetime, *, room_id: str | None = None
    ) -> Automation:
        reminder = await self._automation_store.add(
            AutomationKind.REMINDER, message, at, room_id=room_id
        )
        self._changed.set()
        return reminder

    async def add_routine(
        self,
        instruction: str,
        cron: str,
        timezone: str | None = None,
        *,
        room_id: str | None = None,
    ) -> Automation:
        """Schedule a routine; raises ``ValueError`` for an invalid schedule."""
        if timezone is None:
            timezone = get_localzone_name()
        next_run_at = _next_occurrence(cron, timezone, _now())
        routine = await self._automation_store.add(
            AutomationKind.ROUTINE,
            instruction,
            next_run_at,
            cron=cron,
            timezone=timezone,
            room_id=room_id,
        )
        self._changed.set()
        return routine

    async def automations(self, *, include_finished: bool = False) -> list[Automation]:
        return await self._automation_store.automations(
            include_finished=include_finished
        )

    async def cancel(self, automation_id: str) -> Automation | None:
        """Cancel a scheduled automation or stop a running background task."""
        automation = await self._background_tasks.cancel_running(automation_id)
        if automation is None:
            automation = await self._automation_store.cancel(automation_id)
        self._changed.set()
        return automation

    async def run(
        self, proactive_prompts: ProactivePrompts, isolated_turns: IsolatedTurns
    ) -> None:
        """Carry out due automations until cancelled."""
        await self._automation_store.interrupt_unfinished_runs()
        async with asyncio.TaskGroup() as running:
            while True:
                self._changed.clear()
                now = _now()
                for automation in await self._automation_store.due(now):
                    match automation.kind:
                        case AutomationKind.REMINDER:
                            await self._remind(
                                automation, now, proactive_prompts, running
                            )
                        case AutomationKind.ROUTINE:
                            await self._start_routine(
                                automation,
                                now,
                                running,
                                proactive_prompts,
                                isolated_turns,
                            )
                        case AutomationKind.TASK:
                            await self._background_tasks.run_due(
                                automation, running, proactive_prompts
                            )
                        case AutomationKind.ALARM:
                            await self._ring(
                                automation, now, proactive_prompts, running
                            )
                await self._sleep(now)

    async def _remind(
        self,
        reminder: Automation,
        now: datetime,
        proactive_prompts: ProactivePrompts,
        tasks: asyncio.TaskGroup,
    ) -> None:
        late_by = now - _due_at(reminder)
        if late_by > self._settings.catch_up:
            run_id = await self._automation_store.claim(
                reminder, status=AutomationStatus.MISSED, next_run_at=None
            )
            if run_id is not None:
                logger.info(
                    "Reminder %s is too late to deliver", reminder.automation_id
                )
                await self._automation_store.finish_run(run_id, RunOutcome.MISSED)
            return
        run_id = await self._automation_store.claim(
            reminder, status=AutomationStatus.DONE, next_run_at=None
        )
        if run_id is None:
            return
        late_since = _due_at(reminder) if late_by > _ON_TIME_TOLERANCE else None
        prompt = reminder_prompt(reminder, late_since)
        scheduled = proactive_prompts.submit(prompt, room_id=reminder.room_id)
        tasks.create_task(self._finish_delivery(run_id, scheduled))

    async def _ring(
        self,
        automation: Automation,
        now: datetime,
        proactive_prompts: ProactivePrompts,
        tasks: asyncio.TaskGroup,
    ) -> None:
        alarm = await self._automation_store.alarm(automation.automation_id)
        run_id = await self._automation_store.claim_alarm(automation, now)
        if alarm is None or run_id is None:
            return
        due_at = _due_at(automation)
        late_by = now - due_at
        if late_by > _ALARM_CATCH_UP:
            logger.info("Alarm %s is too late to wake the user", alarm.automation_id)
            await self._automation_store.finish_run(run_id, RunOutcome.MISSED)
            return
        late_since = due_at if late_by > _ON_TIME_TOLERANCE else None
        prompt = alarm_prompt(alarm, due_at, late_since)
        scheduled = proactive_prompts.submit(prompt, room_id=alarm.room_id)
        tasks.create_task(self._finish_delivery(run_id, scheduled))

    async def _start_routine(
        self,
        routine: Automation,
        now: datetime,
        routines: asyncio.TaskGroup,
        proactive_prompts: ProactivePrompts,
        isolated_turns: IsolatedTurns,
    ) -> None:
        assert routine.cron is not None
        assert routine.timezone is not None
        following = _next_occurrence(routine.cron, routine.timezone, now)
        run_id = await self._automation_store.claim(
            routine, status=AutomationStatus.SCHEDULED, next_run_at=following
        )
        if run_id is None:
            return
        if now - _due_at(routine) > _ON_TIME_TOLERANCE:
            # A routine is about its moment, so a late run is not worth having.
            logger.info("Skipping the late run of routine %s", routine.automation_id)
            await self._automation_store.finish_run(run_id, RunOutcome.MISSED)
            return
        routines.create_task(
            self._run_routine(routine, run_id, proactive_prompts, isolated_turns),
            name=f"routine-{routine.automation_id}",
        )

    async def _run_routine(
        self,
        routine: Automation,
        run_id: int,
        proactive_prompts: ProactivePrompts,
        isolated_turns: IsolatedTurns,
    ) -> None:
        try:
            result = await isolated_turns.run(routine_prompt(routine))
        except Exception as error:
            logger.exception("Routine %s failed", routine.automation_id)
            await self._automation_store.finish_run(
                run_id, RunOutcome.FAILED, str(error)
            )
            failure = routine_failure(routine)
            proactive_prompts.submit(failure, room_id=routine.room_id)
            return
        if result.strip():
            report = routine_report(routine, result)
            scheduled = proactive_prompts.submit(report, room_id=routine.room_id)
            await self._finish_delivery(run_id, scheduled, result)
        else:
            await self._automation_store.finish_run(
                run_id, RunOutcome.COMPLETED, result
            )

    async def _finish_delivery(
        self, run_id: int, scheduled: PromptActivation, detail: str | None = None
    ) -> None:
        if scheduled.delivery is not None and not await scheduled.delivery:
            detail = f"Could not deliver speech to room {scheduled.room_id!r}"
            await self._automation_store.finish_run(run_id, RunOutcome.FAILED, detail)
            return
        await self._automation_store.finish_run(run_id, RunOutcome.COMPLETED, detail)

    async def _sleep(self, now: datetime) -> None:
        next_run_at = await self._automation_store.next_run_at()
        seconds = _CLOCK_CHANGE_CHECK_SECONDS
        if next_run_at is not None:
            until_due = (next_run_at - now).total_seconds()
            seconds = min(max(until_due, 0.0), _CLOCK_CHANGE_CHECK_SECONDS)
        try:
            async with asyncio.timeout(seconds):
                await self._changed.wait()
        except TimeoutError:
            pass


def _next_occurrence(cron: str, timezone: str, after: datetime) -> datetime:
    if not croniter.is_valid(cron):
        raise ValueError(f"{cron!r} is not a valid cron expression")
    try:
        zone = ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, ValueError) as error:
        raise ValueError(f"{timezone!r} is not an IANA time zone") from error
    occurrence = croniter(cron, after.astimezone(zone)).get_next(datetime)
    return occurrence.astimezone()


def _due_at(automation: Automation) -> datetime:
    due_at = automation.next_run_at
    assert due_at is not None, "only scheduled automations are due"
    return due_at


def _now() -> datetime:
    return datetime.now().astimezone()

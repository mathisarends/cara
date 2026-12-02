import asyncio
import logging
from contextlib import AsyncExitStack
from dataclasses import dataclass
from datetime import datetime, timedelta
from types import TracebackType
from typing import Self
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from croniter import croniter
from tzlocal import get_localzone_name

from cara.agent import (
    BackgroundWork,
    IsolatedTurns,
    ProactivePrompts,
    PromptActivation,
    TaskResult,
)

from .models import (
    Automation,
    AutomationKind,
    AutomationStatus,
    RunOutcome,
)
from .settings import AutomationSettings
from .store import AutomationStore

logger = logging.getLogger(__name__)

# The loop also wakes at this interval, so a changed system clock or a
# resumed machine delays a run by at most this long.
_MAX_SLEEP_SECONDS = 60.0
# A routine run this late is skipped; a reminder this late mentions the delay.
_ON_TIME = timedelta(minutes=5)


class Scheduler:
    """Keep reminders, routines and background tasks and carry them out when due.

    A reminder speaks once in the current thread. A routine runs on a cron
    schedule, each time as an isolated turn whose result Cara then tells the
    user in the current thread. A background task is due at once: its work
    runs apart from the conversation that handed it off, and Cara reports the
    result in the current thread when it is done. Enter the scheduler before
    use; it opens its store.
    """

    def __init__(
        self,
        automation_store: AutomationStore,
        settings: AutomationSettings | None = None,
    ) -> None:
        self._automation_store = automation_store
        if settings is None:
            settings = AutomationSettings()
        self._settings = settings
        self._changed = asyncio.Event()
        self._resources = AsyncExitStack()
        self._working: dict[str, _TaskWork] = {}

    async def __aenter__(self) -> Self:
        await self._resources.enter_async_context(self._automation_store)
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self._resources.aclose()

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

    async def start_task(
        self, instruction: str, *, room_id: str | None = None
    ) -> Automation:
        """Hand off a background task that starts at once.

        Raises ``ValueError`` while too many tasks are waiting or running.
        """
        open_tasks = [
            automation
            for automation in await self._automation_store.automations()
            if automation.kind is AutomationKind.TASK
        ]
        limit = self._settings.max_background_tasks
        if len(open_tasks) >= limit:
            raise ValueError(
                f"{limit} background tasks are already running; wait for one "
                "to finish or cancel one"
            )
        task = await self._automation_store.add(
            AutomationKind.TASK, instruction, _now(), room_id=room_id
        )
        self._changed.set()
        return task

    async def automations(self, *, include_finished: bool = False) -> list[Automation]:
        return await self._automation_store.automations(
            include_finished=include_finished
        )

    async def cancel(self, automation_id: str) -> Automation | None:
        """Cancel a scheduled automation or stop a running background task."""
        working = self._working.pop(automation_id, None)
        if working is None:
            automation = await self._automation_store.cancel(automation_id)
        else:
            working.work.cancel()
            await asyncio.gather(working.work, return_exceptions=True)
            await self._automation_store.finish_run(
                working.run_id, RunOutcome.CANCELLED
            )
            automation = await self._automation_store.finish(
                automation_id, AutomationStatus.CANCELLED
            )
        self._changed.set()
        return automation

    async def run(
        self,
        proactive_prompts: ProactivePrompts,
        isolated_turns: IsolatedTurns,
        background_work: BackgroundWork,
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
                            await self._start_task(
                                automation, running, proactive_prompts, background_work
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
        prompt = _reminder_prompt(reminder, late_by)
        scheduled = proactive_prompts.submit(prompt, room_id=reminder.room_id)
        tasks.create_task(self._finish_delivery(run_id, scheduled))

    async def _start_routine(
        self,
        routine: Automation,
        now: datetime,
        routines: asyncio.TaskGroup,
        proactive_prompts: ProactivePrompts,
        isolated_turns: IsolatedTurns,
    ) -> None:
        assert routine.cron is not None and routine.timezone is not None
        following = _next_occurrence(routine.cron, routine.timezone, now)
        run_id = await self._automation_store.claim(
            routine, status=AutomationStatus.SCHEDULED, next_run_at=following
        )
        if run_id is None:
            return
        if now - _due_at(routine) > _ON_TIME:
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
            result = await isolated_turns.run(_routine_prompt(routine))
        except Exception as error:
            logger.exception("Routine %s failed", routine.automation_id)
            await self._automation_store.finish_run(
                run_id, RunOutcome.FAILED, str(error)
            )
            failure = _routine_failure(routine)
            proactive_prompts.submit(failure, room_id=routine.room_id)
            return
        if result.strip():
            report = _routine_report(routine, result)
            scheduled = proactive_prompts.submit(report, room_id=routine.room_id)
            await self._finish_delivery(run_id, scheduled, result)
        else:
            await self._automation_store.finish_run(
                run_id, RunOutcome.COMPLETED, result
            )

    async def _start_task(
        self,
        task: Automation,
        running: asyncio.TaskGroup,
        proactive_prompts: ProactivePrompts,
        background_work: BackgroundWork,
    ) -> None:
        run_id = await self._automation_store.claim(
            task, status=AutomationStatus.RUNNING, next_run_at=None
        )
        if run_id is None:
            return
        work = running.create_task(
            self._run_task(task, run_id, proactive_prompts, background_work),
            name=f"task-{task.automation_id}",
        )
        self._working[task.automation_id] = _TaskWork(run_id, work)

    async def _run_task(
        self,
        task: Automation,
        run_id: int,
        proactive_prompts: ProactivePrompts,
        background_work: BackgroundWork,
    ) -> None:
        try:
            report = await self._work_on(task, background_work)
        finally:
            # The work has ended, so cancelling can no longer stop the report.
            self._working.pop(task.automation_id, None)
        await self._automation_store.finish(task.automation_id, report.status)
        scheduled = proactive_prompts.submit(report.prompt, room_id=task.room_id)
        outcome = RunOutcome.FAILED
        if report.status is AutomationStatus.DONE:
            outcome = RunOutcome.COMPLETED
        detail = report.detail
        if scheduled.delivery is not None and not await scheduled.delivery:
            # The result stays with the run, so a heartbeat check can pass it on.
            outcome = RunOutcome.FAILED
            detail = (
                f"Could not deliver speech to room {scheduled.room_id!r}. "
                f"Not delivered: {report.detail}"
            )
        await self._automation_store.finish_run(run_id, outcome, detail)

    async def _work_on(
        self, task: Automation, background_work: BackgroundWork
    ) -> "_TaskReport":
        prompt = _task_prompt(task)
        try:
            result = await background_work.run(prompt, self._settings.task_time_limit)
        except TimeoutError:
            logger.warning("Background task %s ran out of time", task.automation_id)
            failure = _task_failure(task, "ran out of time")
            return _TaskReport(AutomationStatus.FAILED, failure, "Ran out of time")
        except Exception as error:
            # Whatever broke the work, the user is still waiting to hear back.
            logger.exception("Background task %s failed", task.automation_id)
            failure = _task_failure(task, "failed with an error")
            return _TaskReport(AutomationStatus.FAILED, failure, str(error))
        report = _task_report(task, result)
        return _TaskReport(AutomationStatus.DONE, report, result.text)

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
        seconds = _MAX_SLEEP_SECONDS
        if next_run_at is not None:
            until_due = (next_run_at - now).total_seconds()
            seconds = min(max(until_due, 0.0), _MAX_SLEEP_SECONDS)
        try:
            async with asyncio.timeout(seconds):
                await self._changed.wait()
        except TimeoutError:
            pass


@dataclass(frozen=True, slots=True)
class _TaskWork:
    run_id: int
    work: asyncio.Task[None]


@dataclass(frozen=True, slots=True)
class _TaskReport:
    status: AutomationStatus
    # What Cara is asked to tell the user.
    prompt: str
    # The task's result or the failure message, kept with the run.
    detail: str


def _next_occurrence(cron: str, timezone: str, after: datetime) -> datetime:
    if not croniter.is_valid(cron):
        raise ValueError(f"{cron!r} is not a valid cron expression")
    try:
        zone = ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, ValueError) as error:
        raise ValueError(f"{timezone!r} is not an IANA time zone") from error
    occurrence = croniter(cron, after.astimezone(zone)).get_next(datetime)
    return occurrence.astimezone()


def _reminder_prompt(reminder: Automation, late_by: timedelta) -> str:
    set_at = reminder.created_at.strftime("%H:%M on %A")
    lines = [
        f"[Automation] A reminder the user set at {set_at} is due now.",
        f"Reminder: {reminder.instruction}",
        "Remind the user now in one or two short spoken sentences.",
    ]
    if late_by > _ON_TIME:
        due_at = _due_at(reminder).strftime("%H:%M on %A")
        lines.append(f"It was due at {due_at}; say briefly that it comes late.")
    return "\n".join(lines)


def _due_at(automation: Automation) -> datetime:
    due_at = automation.next_run_at
    assert due_at is not None, "only scheduled automations are due"
    return due_at


def _routine_prompt(routine: Automation) -> str:
    destination = (
        f" The scheduled room is {routine.room_id}." if routine.room_id else ""
    )
    return (
        f"[Automation] Carry out this routine now: {routine.instruction}\n"
        f"It runs on the cron schedule {routine.cron} ({routine.timezone}).{destination} "
        "Nobody is listening during this run and you cannot ask questions. "
        "Your final answer is passed on to the user by voice, so write only "
        "what they should hear, in a few short sentences."
    )


def _routine_report(routine: Automation, result: str) -> str:
    return (
        f"[Automation] The routine '{routine.instruction}' just ran in the "
        f"background. Its result:\n{result}\n"
        "Tell the user in short spoken sentences."
    )


def _routine_failure(routine: Automation) -> str:
    return (
        f"[Automation] The routine '{routine.instruction}' failed with an "
        "error and did not run this time. Tell the user in one short spoken "
        "sentence."
    )


def _task_prompt(task: Automation) -> str:
    destination = f" It was handed off in room {task.room_id}." if task.room_id else ""
    return (
        f"[Automation] Work on this task now: {task.instruction}\n"
        f"The user handed it off during a conversation and is not waiting.{destination} "
        "Nobody is listening during this run and you cannot ask questions, so "
        "decide open points yourself and name the assumptions you made. Work "
        "thoroughly with your tools. Your final answer is passed on to the user "
        "by voice: give the result and what it rests on in plain sentences."
    )


def _task_report(task: Automation, result: TaskResult) -> str:
    if result.finished:
        return (
            f"[Automation] The background task '{task.instruction}' is done. "
            f"Its result:\n{result.text}\n"
            "Tell the user what came out of it in short spoken sentences. They "
            "can ask you for the details."
        )
    return (
        f"[Automation] The background task '{task.instruction}' reached its "
        f"limit before it was finished. What it found until then:\n{result.text}\n"
        "Tell the user in short spoken sentences, and say that the result is "
        "incomplete."
    )


def _task_failure(task: Automation, cause: str) -> str:
    return (
        f"[Automation] The background task '{task.instruction}' {cause} and "
        "has no result. Tell the user in one short spoken sentence."
    )


def _now() -> datetime:
    return datetime.now().astimezone()

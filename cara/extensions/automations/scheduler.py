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
    TaskWorker,
)

from .models import (
    Automation,
    AutomationKind,
    AutomationStatus,
    RunOutcome,
    TaskProgress,
)
from .prompts import (
    follow_up_prompt,
    question_prompt,
    reminder_prompt,
    routine_failure,
    routine_prompt,
    routine_report,
    task_failure,
    task_message,
    task_prompt,
    task_report,
)
from .settings import AutomationSettings
from .store import AutomationStore

logger = logging.getLogger(__name__)

# The loop also wakes at this interval, so a changed system clock or a
# resumed machine delays a run by at most this long.
_MAX_SLEEP_SECONDS = 60.0
# A routine run this late is skipped; a reminder this late mentions the delay.
_ON_TIME = timedelta(minutes=5)
# A task's worker session has this ID prefix followed by the automation ID.
_TASK_SESSION_PREFIX = "task-"


class Scheduler:
    """Keep reminders, routines and background tasks and carry them out when due.

    A reminder speaks once in the current thread. A routine runs on a cron
    schedule, each time as an isolated turn whose result Cara then tells the
    user in the current thread. A background task is due at once: its work
    runs apart from the conversation that handed it off, and Cara reports the
    result in the current thread when it is done. While it works, the user can
    change it, answer its questions and ask how far it is; afterwards they can
    follow up, and the task continues in the session it worked in. Enter the
    scheduler before use; it opens its store.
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
        self._questions: dict[str, _OpenQuestion] = {}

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
        await self._require_capacity()
        await self._automation_store.prune_task_sessions(
            _now() - self._settings.task_follow_up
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

    async def tell(self, automation_id: str, message: str) -> Automation:
        """Pass the user's words to a background task.

        They answer the question the task waits on, or change its running
        work. A task that has finished takes them as a follow-up and continues
        in its session. Raises ``ValueError`` when the task cannot take them.
        """
        question = self._questions.get(automation_id)
        working = self._working.get(automation_id)
        if question is not None and not question.answer.done():
            question.answer.set_result(message)
        elif working is not None:
            if not await working.worker.steer(task_message(message)):
                raise ValueError(
                    "The task is just finishing; follow up once it has reported"
                )
        else:
            return await self._follow_up(automation_id, message)
        automation = await self._automation_store.automation(automation_id)
        assert automation is not None
        return automation

    async def ask_user(self, session_id: str, question: str) -> str | None:
        """Ask the user ``question`` for the task that works in ``session_id``.

        Returns the answer, or ``None`` when none came in time. The wait does
        not count towards the task's time limit.
        """
        automation_id = session_id.removeprefix(_TASK_SESSION_PREFIX)
        working = self._working.get(automation_id)
        if working is None or session_id == automation_id:
            raise ValueError("Only a running background task can ask the user")
        if automation_id in self._questions:
            raise ValueError("You are already waiting for an answer")
        answer = asyncio.get_running_loop().create_future()
        self._questions[automation_id] = _OpenQuestion(question, answer)
        task = working.task
        prompt = question_prompt(task, question)
        scheduled = working.proactive_prompts.submit(prompt, room_id=task.room_id)
        wait = self._settings.task_question_wait.total_seconds()
        try:
            async with working.worker.waiting(), asyncio.timeout(wait):
                if scheduled.delivery is not None and not await asyncio.shield(
                    scheduled.delivery
                ):
                    return None
                return await answer
        except TimeoutError:
            return None
        finally:
            del self._questions[automation_id]

    async def progress(self, automation_id: str) -> TaskProgress | None:
        """Where a background task stands; ``None`` if no task has this ID."""
        automation = await self._automation_store.automation(automation_id)
        if automation is None or automation.kind is not AutomationKind.TASK:
            return None
        working = self._working.get(automation_id)
        if working is None:
            return TaskProgress(
                automation_id, automation.instruction, automation.status
            )
        activity = working.worker.activity
        question = self._questions.get(automation_id)
        minutes = (_now() - working.started_at).total_seconds() / 60
        return TaskProgress(
            automation_id,
            automation.instruction,
            automation.status,
            working_for_minutes=round(minutes, 1),
            steps=activity.steps,
            recent_tools=activity.recent_tools,
            latest_note=activity.latest_note,
            open_question=None if question is None else question.text,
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
        await self._automation_store.prune_task_sessions(
            _now() - self._settings.task_follow_up
        )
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
        late_since = _due_at(reminder) if late_by > _ON_TIME else None
        prompt = reminder_prompt(reminder, late_since)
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

    async def _follow_up(self, automation_id: str, message: str) -> Automation:
        automation = await self._automation_store.automation(automation_id)
        if automation is None or automation.kind is not AutomationKind.TASK:
            raise ValueError(f"No background task has the ID {automation_id}")
        if automation.status not in (AutomationStatus.DONE, AutomationStatus.FAILED):
            raise ValueError(
                f"The task is {automation.status} and cannot take a message yet"
            )
        session_id = _session_id(automation_id)
        last_activity = await self._automation_store.last_task_activity(session_id)
        if (
            last_activity is None
            or _now() - last_activity > self._settings.task_follow_up
        ):
            raise ValueError(
                "This task is too long ago to continue; start a new background task"
            )
        await self._require_capacity()
        follow_up = await self._automation_store.follow_up(
            automation_id, message, _now()
        )
        if follow_up is None:
            raise ValueError(f"The task {automation_id} cannot take a follow-up")
        self._changed.set()
        return follow_up

    async def _require_capacity(self) -> None:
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
        session_id = _session_id(task.automation_id)
        worker = background_work.worker(session_id, self._automation_store)
        work = running.create_task(
            self._run_task(task, run_id, proactive_prompts, worker),
            name=session_id,
        )
        self._working[task.automation_id] = _TaskWork(
            task, run_id, work, worker, proactive_prompts, _now()
        )

    async def _run_task(
        self,
        task: Automation,
        run_id: int,
        proactive_prompts: ProactivePrompts,
        worker: TaskWorker,
    ) -> None:
        try:
            report = await self._work_on(task, worker)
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

    async def _work_on(self, task: Automation, worker: TaskWorker) -> "_TaskReport":
        prompt = task_prompt(task) if task.follow_up is None else follow_up_prompt(task)
        try:
            result = await worker.run(prompt, self._settings.task_time_limit)
        except TimeoutError:
            logger.warning("Background task %s ran out of time", task.automation_id)
            failure = task_failure(task, "ran out of time")
            return _TaskReport(AutomationStatus.FAILED, failure, "Ran out of time")
        except Exception as error:
            # Whatever broke the work, the user is still waiting to hear back.
            logger.exception("Background task %s failed", task.automation_id)
            failure = task_failure(task, "failed with an error")
            return _TaskReport(AutomationStatus.FAILED, failure, str(error))
        report = task_report(task, result)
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
    task: Automation
    run_id: int
    work: asyncio.Task[None]
    worker: TaskWorker
    # Where the task's questions go.
    proactive_prompts: ProactivePrompts
    started_at: datetime


@dataclass(frozen=True, slots=True)
class _OpenQuestion:
    text: str
    answer: asyncio.Future[str]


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


def _due_at(automation: Automation) -> datetime:
    due_at = automation.next_run_at
    assert due_at is not None, "only scheduled automations are due"
    return due_at


def _session_id(automation_id: str) -> str:
    return f"{_TASK_SESSION_PREFIX}{automation_id}"


def _now() -> datetime:
    return datetime.now().astimezone()

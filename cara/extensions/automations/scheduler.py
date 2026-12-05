import asyncio
import logging
from contextlib import AsyncExitStack
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
from types import TracebackType
from typing import Self
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from croniter import croniter
from tzlocal import get_localzone_name

from cara.agent import IsolatedTurns, ProactivePrompts, PromptActivation
from cara.tasks import TaskAssignment, TaskWorker, TaskWorkers

from .alarms import (
    alarm_moment,
    exception_on,
    local_date,
    planned_rings,
    rings_regularly,
    weekdays,
)
from .deadline import TaskDeadline
from .models import (
    Alarm,
    AlarmDay,
    AlarmOverview,
    AlarmSchedule,
    Automation,
    AutomationKind,
    AutomationStatus,
    DayPlan,
    RunOutcome,
    TaskProgress,
    Weekday,
)
from .prompts import (
    alarm_prompt,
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
# An alarm that fell due while Cara was not running still wakes the user this
# late; after that the moment to wake them has passed.
_ALARM_CATCH_UP = timedelta(minutes=30)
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
    follow up, and the task continues in the session it worked in. Tasks run
    on ``task_workers``; without them, no task can be handed off. Enter the
    scheduler before use; it opens its store and the workers.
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
        self._working: dict[str, _TaskWork] = {}
        self._questions: dict[str, _OpenQuestion] = {}

    async def __aenter__(self) -> Self:
        await self._resources.enter_async_context(self._automation_store)
        if self._task_workers is not None:
            await self._resources.enter_async_context(self._task_workers)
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

    @property
    def workspaces(self) -> tuple[str, ...]:
        """The named workspaces a background task can work in."""
        if self._task_workers is None:
            return ()
        return self._task_workers.workspaces

    async def start_task(
        self,
        instruction: str,
        *,
        workspace: str | None = None,
        room_id: str | None = None,
    ) -> Automation:
        """Hand off a background task that starts at once.

        Raises ``ValueError`` without task workers, for an unknown workspace
        and while too many tasks are waiting or running.
        """
        if self._task_workers is None:
            raise ValueError("No background worker is configured")
        if workspace is not None and workspace not in self.workspaces:
            known = ", ".join(self.workspaces) or "none"
            raise ValueError(f"No workspace is named {workspace!r}; known: {known}")
        await self._require_capacity()
        task = await self._automation_store.add(
            AutomationKind.TASK,
            instruction,
            _now(),
            room_id=room_id,
            workspace=workspace,
        )
        self._changed.set()
        return task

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
        now = _now()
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
        self._changed.set()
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
        now = _now()
        if not days and once_on is None:
            once_on = local_date(now, timezone)
            if alarm_moment(once_on, time_of_day, timezone) <= now:
                once_on += timedelta(days=1)
        schedule = AlarmSchedule(time_of_day, weekdays(days), once_on, timezone)
        _require_future(schedule, now)
        alarm = await self._automation_store.add_alarm(
            schedule, label=label, wake_up=wake_up, room_id=room_id, now=now
        )
        self._changed.set()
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
        now = _now()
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
        self._changed.set()
        return changed

    async def alarm_overview(self, days_ahead: int) -> AlarmOverview:
        """The alarms and when they ring over the next ``days_ahead`` days."""
        alarms = await self._automation_store.alarms()
        now = _now()
        upcoming = []
        for alarm in alarms:
            rings = planned_rings(alarm, now, days_ahead)
            upcoming.extend(rings)
        upcoming.sort(key=lambda ring: (ring.day, ring.rings_at or time.min))
        return AlarmOverview(tuple(alarms), tuple(upcoming))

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

    async def _ask_user(self, automation_id: str, question: str) -> str | None:
        """Ask the user ``question`` for the running task ``automation_id``.

        Returns the answer, or ``None`` when none came in time. The wait does
        not count towards the task's time limit.
        """
        working = self._working.get(automation_id)
        if working is None:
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
            async with working.deadline.waiting(), asyncio.timeout(wait):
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
                            await self._start_task(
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
        late_since = _due_at(reminder) if late_by > _ON_TIME else None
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
        late_since = due_at if late_by > _ON_TIME else None
        prompt = alarm_prompt(alarm, due_at, late_since)
        scheduled = proactive_prompts.submit(prompt, room_id=alarm.room_id)
        tasks.create_task(self._finish_delivery(run_id, scheduled))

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
        last_run_at = await self._automation_store.last_run_at(automation_id)
        if last_run_at is None or _now() - last_run_at > self._settings.task_follow_up:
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
    ) -> None:
        run_id = await self._automation_store.claim(
            task, status=AutomationStatus.RUNNING, next_run_at=None
        )
        if run_id is None:
            return
        automation_id = task.automation_id
        if self._task_workers is None:
            # A task handed off while workers were configured cannot run now.
            await self._automation_store.finish(automation_id, AutomationStatus.FAILED)
            await self._automation_store.finish_run(
                run_id, RunOutcome.FAILED, "No background worker is configured"
            )
            return
        session_id = _session_id(automation_id)

        async def ask_user(question: str) -> str | None:
            return await self._ask_user(automation_id, question)

        assignment = TaskAssignment(session_id, task.workspace, ask_user)
        worker = self._task_workers.worker(assignment)
        deadline = TaskDeadline(self._settings.task_time_limit)
        work = running.create_task(
            self._run_task(task, run_id, proactive_prompts, worker, deadline),
            name=session_id,
        )
        self._working[automation_id] = _TaskWork(
            task, run_id, work, worker, deadline, proactive_prompts, _now()
        )

    async def _run_task(
        self,
        task: Automation,
        run_id: int,
        proactive_prompts: ProactivePrompts,
        worker: TaskWorker,
        deadline: TaskDeadline,
    ) -> None:
        try:
            report = await self._work_on(task, worker, deadline)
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
        self, task: Automation, worker: TaskWorker, deadline: TaskDeadline
    ) -> "_TaskReport":
        prompt = task_prompt(task) if task.follow_up is None else follow_up_prompt(task)
        try:
            result = await deadline.run(worker, prompt)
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
    deadline: TaskDeadline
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


def _due_at(automation: Automation) -> datetime:
    due_at = automation.next_run_at
    assert due_at is not None, "only scheduled automations are due"
    return due_at


def _session_id(automation_id: str) -> str:
    return f"{_TASK_SESSION_PREFIX}{automation_id}"


def _now() -> datetime:
    return datetime.now().astimezone()

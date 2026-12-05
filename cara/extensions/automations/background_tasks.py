import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from cara.agent import ProactivePrompts
from cara.tasks import TaskAssignment, TaskWorker, TaskWorkers

from .deadline import TaskDeadline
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
    task_failure,
    task_message,
    task_prompt,
    task_report,
)
from .settings import AutomationSettings
from .store import AutomationStore

logger = logging.getLogger(__name__)

# A task's worker session has this ID prefix followed by the automation ID.
_TASK_SESSION_PREFIX = "task-"


class BackgroundTasks:
    """Own active workers, their deadlines and pending questions."""

    def __init__(
        self,
        automation_store: AutomationStore,
        settings: AutomationSettings,
        task_workers: TaskWorkers | None,
        notify_schedule_changed: Callable[[], None],
    ) -> None:
        self._automation_store = automation_store
        self._settings = settings
        self._task_workers = task_workers
        self._notify_schedule_changed = notify_schedule_changed
        self._working: dict[str, _TaskWork] = {}
        self._questions: dict[str, _OpenQuestion] = {}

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
            datetime.now().astimezone(),
            room_id=room_id,
            workspace=workspace,
        )
        self._notify_schedule_changed()
        return task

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
        question_wait = self._settings.task_question_wait
        wait = question_wait.total_seconds()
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
        minutes = (
            datetime.now().astimezone() - working.started_at
        ).total_seconds() / 60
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

    async def cancel_running(self, automation_id: str) -> Automation | None:
        """Stop a running worker, returning None when it has no active work."""
        working = self._working.pop(automation_id, None)
        if working is None:
            return None
        working.work.cancel()
        await asyncio.gather(working.work, return_exceptions=True)
        await self._automation_store.finish_run(working.run_id, RunOutcome.CANCELLED)
        automation = await self._automation_store.finish(
            automation_id, AutomationStatus.CANCELLED
        )
        return automation

    async def _follow_up(self, automation_id: str, message: str) -> Automation:
        automation = await self._automation_store.automation(automation_id)
        if automation is None or automation.kind is not AutomationKind.TASK:
            raise ValueError(f"No background task has the ID {automation_id}")
        if automation.status not in (AutomationStatus.DONE, AutomationStatus.FAILED):
            raise ValueError(
                f"The task is {automation.status} and cannot take a message yet"
            )
        last_run_at = await self._automation_store.last_run_at(automation_id)
        if (
            last_run_at is None
            or datetime.now().astimezone() - last_run_at > self._settings.task_follow_up
        ):
            raise ValueError(
                "This task is too long ago to continue; start a new background task"
            )
        await self._require_capacity()
        follow_up = await self._automation_store.follow_up(
            automation_id, message, datetime.now().astimezone()
        )
        if follow_up is None:
            raise ValueError(f"The task {automation_id} cannot take a follow-up")
        self._notify_schedule_changed()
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

    async def run_due(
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
            task,
            run_id,
            work,
            worker,
            deadline,
            proactive_prompts,
            datetime.now().astimezone(),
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


def _session_id(automation_id: str) -> str:
    return f"{_TASK_SESSION_PREFIX}{automation_id}"

import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from pathlib import Path
from types import TracebackType
from typing import Self
from zoneinfo import ZoneInfo

import pytest
from doubles import ScriptedPrompts, cara_host, is_conversation_notice
from harnessed import Agent, Service
from harnessed.models import AssistantMessage, ModelRequest, UserMessage
from harnessed.testing import ScriptedModel, call, mount_plugin, reply
from harnessed.tools import ToolError

from cara.agent import IsolatedTurns, ProactivePrompts, run_channels
from cara.extensions.automations import (
    AutomationKind,
    Automations,
    AutomationSettings,
    AutomationStatus,
    AutomationStore,
    AutomationTools,
    BackgroundTasks,
    RunOutcome,
    Scheduler,
)
from cara.tasks import TaskActivity, TaskAssignment
from cara.threads import ThreadSettings, ThreadStore

ALWAYS_CONTINUE = ThreadSettings(idle_hours=None, day_starts_at=None)


def test_a_due_reminder_starts_a_turn_in_the_current_thread(tmp_path):
    model = ScriptedModel(
        [
            call(AutomationTools.remind, message="Tee abgiessen", in_minutes=0.01),
            reply("Mache ich."),
            reply("Dein Tee ist fertig."),
        ]
    )

    _run(model, tmp_path, ScriptedPrompts("Erinner mich gleich.", proactive=1))

    *earlier, reminder = _dialogue(model.requests[-1])
    assert earlier == ["Erinner mich gleich.", "Mache ich."]
    assert reminder.startswith("[Automation]")
    assert "Reminder: Tee abgiessen" in reminder
    (done,) = asyncio.run(_automations(tmp_path))
    assert done.status is AutomationStatus.DONE


def test_late_runs_catch_up_within_the_grace_period_or_are_missed(tmp_path):
    async def exercise():
        automation_store = AutomationStore(tmp_path / "automations.sqlite3")
        settings = AutomationSettings(catch_up_hours=12)
        async with Scheduler(automation_store, settings) as scheduler:
            now = datetime.now().astimezone()  # smelt: ignore[tests/nondeterministic-data] -- the scheduler under test reads the wall clock.
            routine = await automation_store.add(
                AutomationKind.ROUTINE,
                "Wetterbericht",
                now - timedelta(hours=14),
                cron="0 7 * * *",
                timezone="Europe/Berlin",
            )
            await scheduler.remind("Pflanzen giessen", now - timedelta(hours=13))
            await scheduler.remind("Muell rausbringen", now - timedelta(hours=2))
            proactive_prompts = ProactivePrompts()
            agent = Agent(model=ScriptedModel([]))
            runner = asyncio.create_task(
                scheduler.run(proactive_prompts, IsolatedTurns(agent))
            )
            try:
                async with asyncio.timeout(5):
                    prompt = await anext(aiter(proactive_prompts.prompts()))
            finally:
                runner.cancel()
                await asyncio.gather(runner, return_exceptions=True)
            automations = await scheduler.automations(include_finished=True)
            runs = await automation_store.runs(routine.automation_id)
        return now, prompt, automations, runs

    now, prompt, automations, runs = asyncio.run(exercise())

    assert "Reminder: Muell rausbringen" in prompt.prompt
    assert "comes late" in prompt.prompt
    by_instruction = {a.instruction: a for a in automations}
    assert by_instruction["Pflanzen giessen"].status is AutomationStatus.MISSED
    assert by_instruction["Muell rausbringen"].status is AutomationStatus.DONE
    routine = by_instruction["Wetterbericht"]
    assert routine.status is AutomationStatus.SCHEDULED
    assert routine.next_run_at is not None
    assert routine.next_run_at > now
    assert routine.next_run_at.astimezone(ZoneInfo("Europe/Berlin")).hour == 7
    assert [run.outcome for run in runs] == [RunOutcome.MISSED]


def test_a_routine_runs_apart_from_the_thread_and_reports_its_result(tmp_path):
    greeting = ScriptedModel([reply("Gern.")])
    _run(greeting, tmp_path, ScriptedPrompts("Ich trinke gerne Tee."))
    routine = asyncio.run(_add_due_routine(tmp_path, "Wetterbericht"))
    model = ScriptedModel([reply("Heute 5 Grad."), reply("Es wird kalt.")])

    _run(model, tmp_path, ScriptedPrompts(proactive=1))

    isolated, relayed = model.requests
    (routine_prompt,) = _dialogue(isolated)
    assert "Carry out this routine now: Wetterbericht" in routine_prompt
    *earlier, report = _dialogue(relayed)
    assert earlier == ["Ich trinke gerne Tee.", "Gern."]
    assert "Heute 5 Grad." in report
    (scheduled,) = asyncio.run(_automations(tmp_path))
    assert scheduled.status is AutomationStatus.SCHEDULED
    assert scheduled.next_run_at is not None
    assert scheduled.next_run_at > routine.created_at


def test_a_failed_routine_tells_the_user_it_did_not_run(tmp_path):
    async def exercise():
        routine = await _add_due_routine(tmp_path, "Wetterbericht")
        automation_store = AutomationStore(tmp_path / "automations.sqlite3")
        async with Scheduler(automation_store) as scheduler:
            proactive_prompts = ProactivePrompts()
            failing_model = ScriptedModel([])
            agent = Agent(model=failing_model)
            runner = asyncio.create_task(
                scheduler.run(proactive_prompts, IsolatedTurns(agent))
            )
            try:
                async with asyncio.timeout(5):
                    prompt = await anext(aiter(proactive_prompts.prompts()))
            finally:
                runner.cancel()
                await asyncio.gather(runner, return_exceptions=True)
            runs = await automation_store.runs(routine.automation_id)
        return prompt, runs

    prompt, runs = asyncio.run(exercise())

    assert prompt.prompt.startswith("[Automation]")
    assert "'Wetterbericht' failed" in prompt.prompt
    assert [run.outcome for run in runs] == [RunOutcome.FAILED]


def test_a_background_task_works_apart_from_the_thread_and_reports_its_result(
    tmp_path,
):
    workers = ScriptedWorkers(_answer("Sencha ist mild."))
    greeting = ScriptedModel([reply("Gern.")])
    _run(greeting, tmp_path, ScriptedPrompts("Ich trinke gerne Tee."))
    asyncio.run(_start_task(tmp_path, "Teesorten vergleichen", workers))
    model = ScriptedModel([reply("Sencha passt zu dir.")])

    _run(model, tmp_path, ScriptedPrompts(proactive=1), workers)

    ((assignment, task_prompt),) = workers.runs
    assert "Work on this task now: Teesorten vergleichen" in task_prompt
    assert assignment.workspace is None
    (relayed,) = model.requests
    *earlier, report = _dialogue(relayed)
    assert earlier == ["Ich trinke gerne Tee.", "Gern."]
    assert "Sencha ist mild." in report
    (done,) = asyncio.run(_automations(tmp_path))
    assert done.status is AutomationStatus.DONE


def test_a_follow_up_continues_the_finished_task_in_its_session(tmp_path):
    workers = ScriptedWorkers(_answer("Sencha ist mild."))
    task = asyncio.run(_start_task(tmp_path, "Teesorten vergleichen", workers))
    first = ScriptedModel([reply("Sencha passt zu dir.")])
    _run(first, tmp_path, ScriptedPrompts(proactive=1), workers)
    asyncio.run(_tell(tmp_path, task.automation_id, "Und wie ist Matcha?"))
    workers.work = _answer("Matcha ist kraeftiger.")
    model = ScriptedModel([reply("Matcha ist kraeftig.")])

    _run(model, tmp_path, ScriptedPrompts(proactive=1), workers)

    (first_assignment, _), (follow_up_assignment, follow_up) = workers.runs
    assert follow_up_assignment.session_id == first_assignment.session_id
    assert "followed up on this task: Und wie ist Matcha?" in follow_up
    report = _dialogue(model.requests[-1])[-1]
    assert "The follow-up 'Und wie ist Matcha?'" in report
    assert "Matcha ist kraeftiger." in report
    (done,) = asyncio.run(_automations(tmp_path))
    assert done.status is AutomationStatus.DONE
    assert done.follow_up is None


def test_a_running_task_asks_the_user_and_takes_what_they_add(tmp_path, monkeypatch):
    async def exercise():
        added: list[str] = []

        async def compare(worker: ScriptedWorker, prompt: str) -> str:
            worker.note("Ich frage nach dem Budget.")
            budget = await worker.assignment.ask_user("Welches Budget?")
            worker.act("compare", note=f"Ich vergleiche Tee {budget}.")
            message = await worker.next_message()
            added.append(message)
            return "Bio-Sencha unter 50 Euro."

        automation_store = AutomationStore(tmp_path / "automations.sqlite3")
        # The wait for the answer below is longer, but does not count.
        settings = AutomationSettings(
            task_time_limit_minutes=1, task_question_wait_minutes=5
        )
        workers = ScriptedWorkers(compare)
        scheduler = Scheduler(automation_store, settings, task_workers=workers)
        async with (
            scheduler,
            mount_plugin(
                AutomationTools(),
                services=[
                    Service(Scheduler, scheduler),
                    Service(BackgroundTasks, scheduler.background_tasks),
                ],
            ) as tools,
        ):
            proactive_prompts = ProactivePrompts()
            prompts = aiter(proactive_prompts.prompts())
            agent = Agent(model=ScriptedModel([]))
            runner = asyncio.create_task(
                scheduler.run(proactive_prompts, IsolatedTurns(agent))
            )
            try:
                task = await tools.start_background_task("Teesorten vergleichen")
                async with asyncio.timeout(5):
                    question = await anext(prompts)
                    waiting = await tools.background_task_progress(task.automation_id)
                _pass_minutes(monkeypatch, 4)
                async with asyncio.timeout(5):
                    await tools.message_background_task(
                        task.automation_id, "unter 50 Euro"
                    )
                    await workers.acted.wait()
                    working = await tools.background_task_progress(task.automation_id)
                    await tools.message_background_task(task.automation_id, "nur Bio")
                    report = await anext(prompts)
            finally:
                runner.cancel()
                await asyncio.gather(runner, return_exceptions=True)
        return question.prompt, waiting, working, added, report.prompt

    question, waiting, working, added, report = asyncio.run(exercise())

    assert "asks the user: Welches Budget?" in question
    assert waiting.open_question == "Welches Budget?"
    assert waiting.latest_note == "Ich frage nach dem Budget."
    assert working.open_question is None
    assert working.recent_tools == ("compare",)
    assert working.steps == 1
    assert working.latest_note == "Ich vergleiche Tee unter 50 Euro."
    # The wait for the answer did not use up the time limit.
    (message,) = added
    assert "nur Bio" in message
    assert "is done" in report
    assert "Bio-Sencha unter 50 Euro." in report


def test_cancelling_a_running_task_stops_its_work_without_a_report(tmp_path):
    async def exercise():
        stopped = asyncio.Event()

        async def work_forever(worker: ScriptedWorker, prompt: str) -> str:
            worker.act("search")
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()
            return ""

        automation_store = AutomationStore(tmp_path / "automations.sqlite3")
        settings = AutomationSettings(max_background_tasks=1)
        workers = ScriptedWorkers(work_forever)
        scheduler = Scheduler(automation_store, settings, task_workers=workers)
        async with (
            scheduler,
            mount_plugin(
                AutomationTools(),
                services=[
                    Service(Scheduler, scheduler),
                    Service(BackgroundTasks, scheduler.background_tasks),
                ],
            ) as tools,
        ):
            proactive_prompts = ProactivePrompts()
            agent = Agent(model=ScriptedModel([]))
            runner = asyncio.create_task(
                scheduler.run(proactive_prompts, IsolatedTurns(agent))
            )
            try:
                task = await tools.start_background_task("Teesorten vergleichen")
                with pytest.raises(ToolError, match="already running"):
                    await tools.start_background_task("Kaffeesorten vergleichen")
                async with asyncio.timeout(5):
                    await workers.acted.wait()
                (running,) = await tools.list_automations()
                cancelled = await tools.cancel_automation(task.automation_id)
            finally:
                runner.cancel()
                await asyncio.gather(runner, return_exceptions=True)
            runs = await automation_store.runs(task.automation_id)
            marker = proactive_prompts.submit("Nothing was reported before this.")
            async with asyncio.timeout(5):
                first_prompt = await anext(aiter(proactive_prompts.prompts()))
        return running, cancelled, runs, stopped.is_set(), first_prompt is marker

    running, cancelled, runs, stopped, nothing_reported = asyncio.run(exercise())

    assert running.status is AutomationStatus.RUNNING
    assert cancelled.status is AutomationStatus.CANCELLED
    assert [run.outcome for run in runs] == [RunOutcome.CANCELLED]
    assert stopped
    assert nothing_reported


def test_a_task_past_its_time_limit_reports_what_it_has_found(tmp_path):
    async def exercise():
        async def search(worker: ScriptedWorker, prompt: str) -> str:
            # The time limit passes while the worker is still searching.
            message = await worker.next_message()
            return f"Bisher: Sencha ist mild. ({message})"

        automation_store = AutomationStore(tmp_path / "automations.sqlite3")
        settings = AutomationSettings(task_time_limit_minutes=0.0001)
        workers = ScriptedWorkers(search)
        scheduler = Scheduler(automation_store, settings, task_workers=workers)
        async with scheduler:
            await scheduler.background_tasks.start_task("Teesorten vergleichen")
            proactive_prompts = ProactivePrompts()
            agent = Agent(model=ScriptedModel([]))
            runner = asyncio.create_task(
                scheduler.run(proactive_prompts, IsolatedTurns(agent))
            )
            try:
                async with asyncio.timeout(5):
                    report = await anext(aiter(proactive_prompts.prompts()))
            finally:
                runner.cancel()
                await asyncio.gather(runner, return_exceptions=True)
        return report.prompt

    report = asyncio.run(exercise())

    assert "reached its limit" in report
    assert "Bisher: Sencha ist mild. (<deadline>" in report


def test_a_task_works_only_in_a_named_workspace(tmp_path):
    async def exercise():
        automation_store = AutomationStore(tmp_path / "automations.sqlite3")
        workers = ScriptedWorkers(_answer("Fertig."), workspaces=("cara",))
        scheduler = Scheduler(automation_store, task_workers=workers)
        async with (
            scheduler,
            mount_plugin(
                AutomationTools(),
                services=[
                    Service(Scheduler, scheduler),
                    Service(BackgroundTasks, scheduler.background_tasks),
                ],
            ) as tools,
        ):
            with pytest.raises(ToolError, match="No workspace is named 'harnessed'"):
                await tools.start_background_task("Tests reparieren", "harnessed")
            task = await tools.start_background_task("Tests reparieren", "cara")
        other_store = AutomationStore(tmp_path / "other.sqlite3")
        unconfigured = Scheduler(other_store)
        async with (
            unconfigured,
            mount_plugin(
                AutomationTools(),
                services=[
                    Service(Scheduler, unconfigured),
                    Service(BackgroundTasks, unconfigured.background_tasks),
                ],
            ) as tools,
        ):
            with pytest.raises(ToolError, match="No background worker"):
                await tools.start_background_task("Tests reparieren")
        return task

    task = asyncio.run(exercise())

    assert task.workspace == "cara"


def test_tools_resolve_times_and_reject_unclear_schedules(tmp_path):
    async def exercise():
        automation_store = AutomationStore(tmp_path / "automations.sqlite3")
        scheduler = Scheduler(automation_store)
        async with (
            scheduler,
            mount_plugin(
                AutomationTools(),
                services=[
                    Service(Scheduler, scheduler),
                    Service(BackgroundTasks, scheduler.background_tasks),
                ],
            ) as tools,
        ):
            before = datetime.now().astimezone()  # smelt: ignore[tests/nondeterministic-data] -- the scheduler under test reads the wall clock.
            reminder = await tools.remind("Anrufen", in_minutes=30)
            assert reminder.next_run_at is not None
            assert reminder.next_run_at - before >= timedelta(minutes=30)
            routine = await tools.schedule_routine(
                "Nachrichten", "30 7 * * 1-5", timezone="Europe/Berlin"
            )
            assert routine.next_run_at is not None
            local = routine.next_run_at.astimezone(ZoneInfo("Europe/Berlin"))
            assert (local.hour, local.minute) == (7, 30)
            assert local.weekday() < 5

            with pytest.raises(ToolError, match="exactly one"):
                await tools.remind("Anrufen", in_minutes=5, at="2030-01-01T08:00")
            with pytest.raises(ToolError, match="exactly one"):
                await tools.remind("Anrufen")
            with pytest.raises(ToolError, match="already passed"):
                await tools.remind("Anrufen", at="2020-01-01T08:00")
            with pytest.raises(ToolError, match="cron"):
                await tools.schedule_routine("Nachrichten", "every morning")
            with pytest.raises(ToolError, match="IANA"):
                await tools.schedule_routine("Nachrichten", "0 7 * * *", "Mars/Base")

            cancelled = await tools.cancel_automation(reminder.automation_id)
            assert cancelled.status is AutomationStatus.CANCELLED
            assert await tools.list_automations() == [routine]
            with pytest.raises(ToolError, match="No automation"):
                await tools.cancel_automation("unknown")

            delivered = await tools.remind("Lueften", in_minutes=1)
            await automation_store.claim(
                delivered, status=AutomationStatus.DONE, next_run_at=None
            )
            with pytest.raises(ToolError, match="already finished"):
                await tools.cancel_automation(delivered.automation_id)

    asyncio.run(exercise())


class ScriptedWorker:
    """Work on a task as a script says, and keep what reached the work."""

    def __init__(self, workers: "ScriptedWorkers", assignment: TaskAssignment) -> None:
        self.assignment = assignment
        self._workers = workers
        self._messages: asyncio.Queue[str] = asyncio.Queue()
        self._actions: list[str] = []
        self._note: str | None = None
        self._ended = False

    @property
    def activity(self) -> TaskActivity:
        return TaskActivity(len(self._actions), tuple(self._actions), self._note)

    async def run(self, prompt: str) -> str:
        self._workers.runs.append((self.assignment, prompt))
        try:
            return await self._workers.work(self, prompt)
        finally:
            self._ended = True

    async def steer(self, message: str) -> bool:
        if self._ended:
            return False
        self._messages.put_nowait(message)
        return True

    async def next_message(self) -> str:
        return await self._messages.get()

    def note(self, text: str) -> None:
        self._note = text

    def act(self, action: str, *, note: str | None = None) -> None:
        self._actions.append(action)
        if note is not None:
            self._note = note
        self._workers.acted.set()


class ScriptedWorkers:
    """Open scripted workers and record each run's assignment and prompt."""

    def __init__(
        self,
        work: Callable[[ScriptedWorker, str], Awaitable[str]],
        *,
        workspaces: tuple[str, ...] = (),
    ) -> None:
        self.work = work
        self.runs: list[tuple[TaskAssignment, str]] = []
        self.acted = asyncio.Event()
        self._workspaces = workspaces

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        pass

    @property
    def workspaces(self) -> tuple[str, ...]:
        return self._workspaces

    def worker(self, assignment: TaskAssignment) -> ScriptedWorker:
        return ScriptedWorker(self, assignment)


def _pass_minutes(monkeypatch: pytest.MonkeyPatch, minutes: float) -> None:
    """Move the running loop's clock ahead, so timers within ``minutes`` are due."""
    loop = asyncio.get_running_loop()
    loop_time = loop.time
    monkeypatch.setattr(loop, "time", lambda: loop_time() + minutes * 60)


def _answer(text: str) -> Callable[[ScriptedWorker, str], Awaitable[str]]:
    async def work(worker: ScriptedWorker, prompt: str) -> str:
        return text

    return work


def _run(
    model: ScriptedModel,
    directory: Path,
    prompts: ScriptedPrompts,
    task_workers: ScriptedWorkers | None = None,
) -> None:
    thread_store = ThreadStore(directory / "threads.sqlite3")
    scheduler = _scheduler(directory, task_workers)
    host = cara_host(
        model,
        plugins=[
            Service(Scheduler, scheduler),
            Service(BackgroundTasks, scheduler.background_tasks),
            AutomationTools(),
        ],
        host_plugins=[Automations(scheduler), prompts],
        thread_store=thread_store,
        thread_settings=ALWAYS_CONTINUE,
    )
    asyncio.run(run_channels(host))


async def _add_due_routine(directory: Path, instruction: str):
    automation_store = AutomationStore(directory / "automations.sqlite3")
    async with automation_store:
        now = datetime.now().astimezone()  # smelt: ignore[tests/nondeterministic-data] -- the scheduler under test reads the wall clock.
        return await automation_store.add(
            AutomationKind.ROUTINE,
            instruction,
            now,
            cron="0 7 * * *",
            timezone="Europe/Berlin",
        )


async def _start_task(directory: Path, instruction: str, workers: ScriptedWorkers):
    async with _scheduler(directory, workers) as scheduler:
        return await scheduler.background_tasks.start_task(instruction)


async def _tell(directory: Path, automation_id: str, message: str):
    async with _scheduler(directory) as scheduler:
        return await scheduler.background_tasks.tell(automation_id, message)


async def _automations(directory: Path):
    async with _scheduler(directory) as scheduler:
        return await scheduler.automations(include_finished=True)


def _scheduler(
    directory: Path, task_workers: ScriptedWorkers | None = None
) -> Scheduler:
    automation_store = AutomationStore(directory / "automations.sqlite3")
    return Scheduler(automation_store, task_workers=task_workers)


def _dialogue(request: ModelRequest) -> list[str]:
    return [
        message.text
        for message in request.messages
        if isinstance(message, UserMessage | AssistantMessage)
        and message.text
        and not is_conversation_notice(message)
    ]

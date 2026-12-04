import asyncio
from collections.abc import AsyncGenerator
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from doubles import ScriptedPrompts, cara_host
from harnessed import Agent, Service
from harnessed.models import (
    AssistantMessage,
    ModelChunk,
    ModelRequest,
    ToolCall,
    UserMessage,
)
from harnessed.testing import CallbackModel, ScriptedModel, call, mount_plugin, reply
from harnessed.tools import ToolError

from cara.agent import BackgroundWork, IsolatedTurns, ProactivePrompts, run_channels
from cara.extensions.automations import (
    AutomationKind,
    Automations,
    AutomationSettings,
    AutomationStatus,
    AutomationStore,
    AutomationTools,
    RunOutcome,
    Scheduler,
    TaskQuestions,
)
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
                scheduler.run(
                    proactive_prompts, IsolatedTurns(agent), BackgroundWork(agent)
                )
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
    assert routine.next_run_at is not None and routine.next_run_at > now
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
                scheduler.run(
                    proactive_prompts, IsolatedTurns(agent), BackgroundWork(agent)
                )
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
    greeting = ScriptedModel([reply("Gern.")])
    _run(greeting, tmp_path, ScriptedPrompts("Ich trinke gerne Tee."))
    asyncio.run(_start_task(tmp_path, "Teesorten vergleichen"))
    model = ScriptedModel([reply("Sencha ist mild."), reply("Sencha passt zu dir.")])

    _run(model, tmp_path, ScriptedPrompts(proactive=1))

    worker, relayed = model.requests
    (task_prompt,) = _dialogue(worker)
    assert "Work on this task now: Teesorten vergleichen" in task_prompt
    *earlier, report = _dialogue(relayed)
    assert earlier == ["Ich trinke gerne Tee.", "Gern."]
    assert "Sencha ist mild." in report
    (done,) = asyncio.run(_automations(tmp_path))
    assert done.status is AutomationStatus.DONE


def test_a_follow_up_continues_the_finished_task_with_what_it_found(tmp_path):
    task = asyncio.run(_start_task(tmp_path, "Teesorten vergleichen"))
    first = ScriptedModel([reply("Sencha ist mild."), reply("Sencha passt zu dir.")])
    _run(first, tmp_path, ScriptedPrompts(proactive=1))
    asyncio.run(_tell(tmp_path, task.automation_id, "Und wie ist Matcha?"))
    model = ScriptedModel(
        [reply("Matcha ist kraeftiger."), reply("Matcha ist kraeftig.")]
    )

    _run(model, tmp_path, ScriptedPrompts(proactive=1))

    worker, relayed = model.requests
    task_prompt, earlier_result, follow_up = _dialogue(worker)
    assert "Teesorten vergleichen" in task_prompt
    assert earlier_result == "Sencha ist mild."
    assert "followed up on this task: Und wie ist Matcha?" in follow_up
    report = _dialogue(relayed)[-1]
    assert "The follow-up 'Und wie ist Matcha?'" in report
    assert "Matcha ist kraeftiger." in report
    (done,) = asyncio.run(_automations(tmp_path))
    assert done.status is AutomationStatus.DONE
    assert done.follow_up is None


def test_a_running_task_asks_the_user_and_takes_what_they_add(tmp_path):
    async def exercise():
        comparing = asyncio.Event()
        added = asyncio.Event()

        async def answers(request: ModelRequest) -> AsyncGenerator[ModelChunk]:
            texts = _texts(request)
            if any("nur Bio" in text for text in texts):
                yield ModelChunk(text="Bio-Sencha unter 50 Euro.")
            elif any("unter 50 Euro" in text for text in texts):
                comparing.set()
                await added.wait()
                yield ModelChunk(text="Ich vergleiche noch.")
            else:
                question = ToolCall("ask_user", {"question": "Welches Budget?"})
                yield ModelChunk(text="Ich frage nach dem Budget.")
                yield ModelChunk(tool_call=question)

        automation_store = AutomationStore(tmp_path / "automations.sqlite3")
        # The wait for the answer below is longer, but does not count.
        settings = AutomationSettings(task_time_limit_minutes=0.005)
        scheduler = Scheduler(automation_store, settings)
        worker_agent = Agent(
            model=CallbackModel(answers),
            plugins=[Service(Scheduler, scheduler), TaskQuestions()],
        )
        async with (
            scheduler,
            mount_plugin(
                AutomationTools(), services=[Service(Scheduler, scheduler)]
            ) as tools,
        ):
            proactive_prompts = ProactivePrompts()
            prompts = aiter(proactive_prompts.prompts())
            runner = asyncio.create_task(
                scheduler.run(
                    proactive_prompts,
                    IsolatedTurns(worker_agent),
                    BackgroundWork(worker_agent),
                )
            )
            try:
                task = await tools.start_background_task("Teesorten vergleichen")
                async with asyncio.timeout(5):
                    question = await anext(prompts)
                    waiting = await tools.background_task_progress(task.automation_id)
                    await asyncio.sleep(0.5)
                    await tools.message_background_task(
                        task.automation_id, "unter 50 Euro"
                    )
                    await comparing.wait()
                    working = await tools.background_task_progress(task.automation_id)
                    await tools.message_background_task(task.automation_id, "nur Bio")
                    added.set()
                    report = await anext(prompts)
            finally:
                runner.cancel()
                await asyncio.gather(runner, return_exceptions=True)
        return question.prompt, waiting, working, report.prompt

    question, waiting, working, report = asyncio.run(exercise())

    assert "asks the user: Welches Budget?" in question
    assert waiting.open_question == "Welches Budget?"
    assert working.open_question is None
    assert working.recent_tools == ("ask_user",)
    assert working.steps == 2
    assert working.latest_note == "Ich frage nach dem Budget."
    assert "is done" in report
    assert "Bio-Sencha unter 50 Euro." in report


def test_cancelling_a_running_task_stops_its_work_without_a_report(tmp_path):
    async def exercise():
        working = asyncio.Event()

        async def never_answers(request: ModelRequest) -> AsyncGenerator[ModelChunk]:
            working.set()
            await asyncio.Event().wait()
            yield ModelChunk(text="")

        automation_store = AutomationStore(tmp_path / "automations.sqlite3")
        settings = AutomationSettings(max_background_tasks=1)
        scheduler = Scheduler(automation_store, settings)
        async with (
            scheduler,
            mount_plugin(
                AutomationTools(), services=[Service(Scheduler, scheduler)]
            ) as tools,
        ):
            proactive_prompts = ProactivePrompts()
            agent = Agent(model=CallbackModel(never_answers))
            runner = asyncio.create_task(
                scheduler.run(
                    proactive_prompts, IsolatedTurns(agent), BackgroundWork(agent)
                )
            )
            try:
                task = await tools.start_background_task("Teesorten vergleichen")
                with pytest.raises(ToolError, match="already running"):
                    await tools.start_background_task("Kaffeesorten vergleichen")
                async with asyncio.timeout(5):
                    await working.wait()
                (running,) = await tools.list_automations()
                cancelled = await tools.cancel_automation(task.automation_id)
            finally:
                runner.cancel()
                await asyncio.gather(runner, return_exceptions=True)
            runs = await automation_store.runs(task.automation_id)
            marker = proactive_prompts.submit("Nothing was reported before this.")
            async with asyncio.timeout(5):
                first_prompt = await anext(aiter(proactive_prompts.prompts()))
        return running, cancelled, runs, first_prompt is marker

    running, cancelled, runs, nothing_reported = asyncio.run(exercise())

    assert running.status is AutomationStatus.RUNNING
    assert cancelled.status is AutomationStatus.CANCELLED
    assert [run.outcome for run in runs] == [RunOutcome.CANCELLED]
    assert nothing_reported


def test_a_task_past_its_time_limit_reports_what_it_has_found():
    async def answers(request: ModelRequest) -> AsyncGenerator[ModelChunk]:
        if any("<deadline>" in text for text in _dialogue(request)):
            yield ModelChunk(text="Bisher: Sencha ist mild.")
        else:
            # The time limit passes while the model is still working.
            await asyncio.sleep(0.05)
            yield ModelChunk(text="Ich suche noch.")

    async def exercise():
        background_work = BackgroundWork(Agent(model=CallbackModel(answers)))
        worker = background_work.worker()
        async with asyncio.timeout(5):
            return await worker.run("Teesorten vergleichen", timedelta(milliseconds=1))

    result = asyncio.run(exercise())

    assert result.text == "Bisher: Sencha ist mild."
    assert not result.finished


def test_tools_resolve_times_and_reject_unclear_schedules(tmp_path):
    async def exercise():
        automation_store = AutomationStore(tmp_path / "automations.sqlite3")
        scheduler = Scheduler(automation_store)
        async with (
            scheduler,
            mount_plugin(
                AutomationTools(), services=[Service(Scheduler, scheduler)]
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


def _run(model: ScriptedModel, directory: Path, prompts: ScriptedPrompts) -> None:
    thread_store = ThreadStore(directory / "threads.sqlite3")
    scheduler = _scheduler(directory)
    host = cara_host(
        model,
        plugins=[AutomationTools()],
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


async def _start_task(directory: Path, instruction: str):
    async with _scheduler(directory) as scheduler:
        return await scheduler.start_task(instruction)


async def _tell(directory: Path, automation_id: str, message: str):
    async with _scheduler(directory) as scheduler:
        return await scheduler.tell(automation_id, message)


async def _automations(directory: Path):
    async with _scheduler(directory) as scheduler:
        return await scheduler.automations(include_finished=True)


def _scheduler(directory: Path) -> Scheduler:
    automation_store = AutomationStore(directory / "automations.sqlite3")
    return Scheduler(automation_store)


def _dialogue(request: ModelRequest) -> list[str]:
    return [
        message.text
        for message in request.messages
        if isinstance(message, UserMessage | AssistantMessage) and message.text
    ]


def _texts(request: ModelRequest) -> list[str]:
    return [message.text for message in request.messages if message.text]

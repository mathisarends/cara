import asyncio
import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from doubles import ScriptedPrompts, cara_host, in_background
from harnessed import Agent, Service
from harnessed.models import ModelRequest, UserMessage
from harnessed.testing import ScriptedModel, call, mount_plugin, reply
from harnessed.tools import ToolError

from cara.agent import IsolatedTurns, run_channels
from cara.extensions.automations import (
    AutomationKind,
    Automations,
    AutomationStatus,
    AutomationStore,
    RunOutcome,
    Scheduler,
)
from cara.extensions.heartbeat import Heartbeat, HeartbeatTools
from cara.threads import ThreadSettings, ThreadStore

ALWAYS_CONTINUE = ThreadSettings(idle_hours=None, day_starts_at=None)
HOURLY = "0 7-22 * * *"


async def test_a_checklist_without_entries_is_skipped_without_the_model(tmp_path):
    (tmp_path / "HEARTBEAT.md").write_text(
        "# Heartbeat\n\n<!-- Follow-ups go here. -->\n- [ ]\n", encoding="utf-8"
    )
    model = ScriptedModel([])

    await _check_once(tmp_path, model)

    assert model.requests == []


async def test_a_notice_from_a_check_reaches_the_next_conversation_once(tmp_path):
    (tmp_path / "HEARTBEAT.md").write_text(
        "- Sag Bescheid, wenn das Paket versendet wurde (bis 10.12.)\n",
        encoding="utf-8",
    )
    _leave_notice_from_earlier_check(tmp_path, "Der Waschgang ist fertig.")
    check = ScriptedModel([call("final_answer", notice="Dein Paket ist unterwegs.")])

    await _check_once(tmp_path, check)

    (check_request,) = check.requests
    check_prompt = _texts(check_request)[0]
    assert check_prompt.startswith("[Heartbeat]")
    assert "Sag Bescheid, wenn das Paket versendet wurde" in check_prompt
    assert "Der Waschgang ist fertig." in check_prompt
    conversation = ScriptedModel([reply("Hallo!"), reply("Gern.")])

    await _converse(conversation, tmp_path, ScriptedPrompts("Hallo", "Danke"))

    first, second = conversation.requests
    notices = [text for text in _texts(first) if "<heartbeat_notice" in text]
    assert len(notices) == 1
    assert notices[0].index("Der Waschgang ist fertig.") < notices[0].index(
        "Dein Paket ist unterwegs."
    )
    repeated = [text for text in _texts(second) if "<heartbeat_notice" in text]
    assert repeated == notices
    assert _pending_notices(tmp_path) == []


async def test_a_check_looks_at_reminders_that_could_not_be_delivered(tmp_path):
    await _fail_reminder(tmp_path, "Tee abgiessen")
    check = ScriptedModel(
        [call("final_answer", notice="Die Tee-Erinnerung kam nicht an.")]
    )

    await _check_once(tmp_path, check)

    check_prompt = _texts(check.requests[0])[0]
    assert "'Tee abgiessen'" in check_prompt
    assert "Could not deliver speech to room 'kitchen'" in check_prompt
    pending = _pending_notices(tmp_path)
    assert pending == ["Die Tee-Erinnerung kam nicht an."]


async def test_a_paused_heartbeat_skips_its_checks_until_resumed(tmp_path, monkeypatch):
    (tmp_path / "HEARTBEAT.md").write_text("- Paket verfolgen\n", encoding="utf-8")
    model = ScriptedModel([])
    waits_for_next_check = asyncio.Event()

    async def sleep(seconds: float) -> None:
        waits_for_next_check.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(asyncio, "sleep", sleep)

    scheduler, heartbeat = _automations(tmp_path)
    heartbeat_tools = HeartbeatTools()
    heartbeat_service = Service(Heartbeat, heartbeat)
    async with (
        scheduler,
        mount_plugin(heartbeat_tools, services=[heartbeat_service]) as tools,
    ):
        with pytest.raises(ToolError, match="exactly one of for_minutes"):
            await tools.pause_heartbeat()
        paused = await tools.pause_heartbeat(for_minutes=120)
        isolated_turns = IsolatedTurns(Agent(model=model))
        async with in_background(heartbeat.run(isolated_turns)):
            async with asyncio.timeout(5):
                await waits_for_next_check.wait()
        skipped = await tools.heartbeat_status()
        resumed = await tools.resume_heartbeat()

    assert model.requests == []
    assert paused.paused_until is not None
    assert paused.next_check_at > paused.paused_until
    assert skipped.last_check_at is None
    assert resumed.paused_until is None


async def _converse(
    model: ScriptedModel, directory: Path, prompts: ScriptedPrompts
) -> None:
    scheduler, heartbeat = _automations(directory)
    heartbeat_service = Service(Heartbeat, heartbeat)
    host = cara_host(
        model,
        plugins=[heartbeat_service, HeartbeatTools()],
        host_plugins=[Automations(scheduler), prompts],
        thread_store=ThreadStore(directory / "threads.sqlite3"),
        thread_settings=ALWAYS_CONTINUE,
    )
    await run_channels(host)


async def _check_once(directory: Path, model: ScriptedModel) -> None:
    scheduler, heartbeat = _automations(directory)
    async with scheduler:
        heartbeat_service = Service(Heartbeat, heartbeat)
        agent = Agent(model=model, plugins=[heartbeat_service, HeartbeatTools()])
        isolated_turns = IsolatedTurns(agent)
        async with in_background(heartbeat.run(isolated_turns)):
            async with asyncio.timeout(5):
                while heartbeat.status().last_check_at is None:
                    await asyncio.sleep(0.01)


def _leave_notice_from_earlier_check(directory: Path, text: str) -> None:
    state = {
        "checked_at": None,
        "paused_until": None,
        "notices": [{"text": text, "created_at": "2026-12-01T08:00:00+01:00"}],
    }
    content = json.dumps(state)
    (directory / "heartbeat.json").write_text(content, encoding="utf-8")


def _pending_notices(directory: Path) -> list[str]:
    content = (directory / "heartbeat.json").read_text(encoding="utf-8")
    state = json.loads(content)
    return [notice["text"] for notice in state["notices"]]


async def _fail_reminder(directory: Path, message: str) -> None:
    async with AutomationStore(directory / "automations.sqlite3") as store:
        due_at = (
            datetime.now().astimezone() - timedelta(minutes=5)
        )  # smelt: ignore[tests/nondeterministic-data] -- the heartbeat under test reads the wall clock.
        reminder = await store.add(AutomationKind.REMINDER, message, due_at)
        run_id = await store.claim(
            reminder, status=AutomationStatus.DONE, next_run_at=None
        )
        assert run_id is not None
        await store.finish_run(
            run_id, RunOutcome.FAILED, "Could not deliver speech to room 'kitchen'"
        )


def _automations(directory: Path) -> tuple[Scheduler, Heartbeat]:
    automation_store = AutomationStore(directory / "automations.sqlite3")
    scheduler = Scheduler(automation_store)
    heartbeat = Heartbeat(
        automation_store,
        HOURLY,
        directory / "HEARTBEAT.md",
        directory / "heartbeat.json",
    )
    return scheduler, heartbeat


def _texts(request: ModelRequest) -> list[str]:
    return [
        message.text
        for message in request.messages
        if isinstance(message, UserMessage) and message.text
    ]

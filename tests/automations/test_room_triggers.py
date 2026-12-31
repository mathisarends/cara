import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import datetime, time, timedelta
from pathlib import Path
from typing import Any

import pytest
from doubles import in_background
from harnessed import Agent, Service
from harnessed.testing import ScriptedModel, mount_plugin
from harnessed.tools import ToolError

from cara.agent import IsolatedTurns, ProactivePrompts, PromptActivation
from cara.automations import (
    AutomationStatus,
    AutomationStore,
    RoomEntry,
    RoomTriggers,
    RoomTriggerTools,
    RunOutcome,
    Scheduler,
)
from cara.situation import VOICE_ORIGIN, RoomRouting, RoomSettings, VoiceOrigin

_ROOMS = {
    "office": RoomSettings(name="Office", speech_output="desk"),
    "kitchen": RoomSettings(name="Kitchen", speech_output="counter"),
    "hall": RoomSettings(name="Hall"),
}
_LAUNDRY = "Remind the user of the laundry"


class _RunningCara:
    def __init__(self, scheduler: Scheduler, tools: RoomTriggerTools) -> None:
        self.scheduler = scheduler
        self.tools = tools
        self.proactive_prompts = ProactivePrompts()
        self._prompts = aiter(self.proactive_prompts.prompts())

    async def ask_in_office(self, instruction: str, room_id: str, **options: Any):
        token = VOICE_ORIGIN.set(VoiceOrigin("office"))
        try:
            return await self.tools.when_room_entered(instruction, room_id, **options)
        finally:
            VOICE_ORIGIN.reset(token)

    async def enter(self, room_id: str) -> PromptActivation | None:
        self.scheduler.room_triggers.room_entered(room_id)
        try:
            async with asyncio.timeout(0.5):
                return await anext(self._prompts)
        except TimeoutError:
            self._prompts = aiter(self.proactive_prompts.prompts())
            return None


@asynccontextmanager
async def _cara(directory: Path) -> AsyncGenerator[_RunningCara]:
    async def select_output(speech: str, music: str | None) -> None:
        raise AssertionError("Choosing a room for a trigger cannot switch outputs")

    routing = RoomRouting(_ROOMS, default_output="desk", select_output=select_output)
    automation_store = AutomationStore(directory / "automations.sqlite3")
    scheduler = Scheduler(automation_store, room_routing=routing)
    async with (
        scheduler,
        mount_plugin(
            RoomTriggerTools(("hall", "kitchen", "office")),
            services=[Service(RoomTriggers, scheduler.room_triggers)],
        ) as tools,
    ):
        cara = _RunningCara(scheduler, tools)
        agent = Agent(model=ScriptedModel([]))
        isolated_turns = IsolatedTurns(agent)
        async with in_background(scheduler.run(cara.proactive_prompts, isolated_turns)):
            yield cara


async def test_the_next_visit_after_a_restart_sets_off_the_reminder_once(tmp_path):
    async with _cara(tmp_path) as cara:
        waiting = await cara.ask_in_office(_LAUNDRY, "kitchen")

    async with _cara(tmp_path) as cara:
        assert await cara.scheduler.automations() == [waiting]
        assert await cara.enter("office") is None
        prompt = await cara.enter("kitchen")
        assert prompt is not None
        prompt.finish(delivered=True)
        assert await cara.enter("kitchen") is None
        (done,) = await cara.scheduler.automations(include_finished=True)

    assert prompt.room_id == "kitchen"
    assert _LAUNDRY in prompt.prompt
    assert done.status is AutomationStatus.DONE


async def test_a_repeating_trigger_rests_until_its_cooldown_has_passed(tmp_path):
    async with _cara(tmp_path) as cara:
        await cara.ask_in_office("Turn on the light", "kitchen", repeat=True)
        assert await cara.enter("kitchen") is not None
        assert await cara.enter("kitchen") is None

    async with AutomationStore(tmp_path / "automations.sqlite3") as automation_store:
        room_triggers = RoomTriggers(automation_store, None, lambda: None)
        now = datetime.now().astimezone()  # smelt: ignore[tests/nondeterministic-data] -- the store stamps runs with the wall clock.
        room_triggers.room_entered("kitchen")
        resting = await room_triggers.claim_entered(now + timedelta(minutes=29))
        room_triggers.room_entered("kitchen")
        rested = await room_triggers.claim_entered(now + timedelta(minutes=31))
        (trigger,) = await automation_store.triggers()

    assert resting == []
    assert len(rested) == 1
    assert trigger.room_entry == RoomEntry("kitchen", cooldown_minutes=30)


async def test_a_room_without_a_speaker_is_answered_where_the_user_asked(tmp_path):
    async with _cara(tmp_path) as cara:
        await cara.ask_in_office("Remind the user of the umbrella", "hall")
        prompt = await cara.enter("hall")

    assert prompt is not None
    assert prompt.room_id == "office"
    assert "Room hall has no speaker" in prompt.prompt


async def test_an_undelivered_trigger_counts_as_a_failed_run(tmp_path):
    async with _cara(tmp_path) as cara:
        trigger = await cara.ask_in_office(_LAUNDRY, "kitchen")
        prompt = await cara.enter("kitchen")
        assert prompt is not None
        prompt.finish(delivered=False)
        await cara.enter("office")

    async with AutomationStore(tmp_path / "automations.sqlite3") as automation_store:
        runs = await automation_store.runs(trigger.automation_id)
    assert [run.outcome for run in runs] == [RunOutcome.FAILED]


async def test_a_cancelled_trigger_stays_silent(tmp_path):
    async with _cara(tmp_path) as cara:
        trigger = await cara.ask_in_office(_LAUNDRY, "kitchen")
        await cara.scheduler.cancel(trigger.automation_id)
        assert await cara.enter("kitchen") is None


@pytest.mark.parametrize(
    ("starts_at", "ends_at", "hour", "fires"),
    [
        (time(6), time(11), 5, False),
        (time(6), time(11), 6, True),
        (time(6), time(11), 11, False),
        (time(22), time(2), 23, True),
        (time(22), time(2), 1, True),
        (time(22), time(2), 12, False),
    ],
)
async def test_a_trigger_keeps_to_its_time_window(
    tmp_path, starts_at, ends_at, hour, fires
):
    async with AutomationStore(tmp_path / "automations.sqlite3") as automation_store:
        room_triggers = RoomTriggers(automation_store, None, lambda: None)
        room_entry = RoomEntry("kitchen", starts_at, ends_at)
        await room_triggers.add("Turn on the light", room_entry)
        room_triggers.room_entered("kitchen")
        now = datetime(2026, 12, 12, hour).astimezone()
        runs = await room_triggers.claim_entered(now)
    assert bool(runs) is fires


async def test_unclear_requests_are_rejected(tmp_path):
    async with _cara(tmp_path) as cara:
        tools = cara.tools
        with pytest.raises(ToolError, match="No sensor watches room 'attic'"):
            await tools.when_room_entered(_LAUNDRY, "attic")
        with pytest.raises(ToolError, match="both a start and an end"):
            await tools.when_room_entered(_LAUNDRY, "kitchen", starts_at="06:00")
        with pytest.raises(ToolError, match="Only a repeating trigger"):
            await tools.when_room_entered(_LAUNDRY, "kitchen", cooldown_minutes=5)
        assert await cara.scheduler.automations() == []

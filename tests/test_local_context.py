import asyncio
from datetime import datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest
from doubles import ScriptedPrompts
from harnessed.models import SystemMessage, ToolMessage
from harnessed.plugins import Filesystem
from harnessed.testing import ScriptedModel, call, mount_plugin, reply

from cara.agent import CaraAgent
from cara.clock import Clock
from cara.memory import memory_plugins


def test_clock_resolves_date_and_weekday_across_the_date_line():
    instant = datetime.fromisoformat("2026-11-30T02:00:00+00:00")

    async def exercise():
        clock = Clock()
        async with mount_plugin(clock) as plugin:
            with patch("cara.clock.plugin.datetime") as clock_time:
                clock_time.now.side_effect = instant.astimezone
                west = await plugin.local_datetime("Pacific/Honolulu")
                east = await plugin.local_datetime("Pacific/Kiritimati")
            assert west.local_datetime.isoformat() == "2026-11-29T16:00:00-10:00"
            assert east.local_datetime.isoformat() == "2026-11-30T16:00:00+14:00"
            assert east.weekday == instant.astimezone(ZoneInfo(east.timezone)).strftime(
                "%A"
            )
            with pytest.raises(ValueError, match="IANA"):
                await plugin.local_datetime("Mars/Olympus")

    asyncio.run(exercise())


def test_agent_remembers_user_supplied_location_after_restart(tmp_path):
    memory_directory = tmp_path / "memory"
    first = ScriptedModel(
        [
            call(Filesystem.read_file, path="location.txt"),
            reply("In welchem Ort steht das Geraet?"),
            call(Filesystem.write_file, path="location.txt", text="10178 Berlin"),
            reply("Standort gespeichert."),
        ]
    )
    returning = ScriptedModel(
        [call(Filesystem.read_file, path="location.txt"), reply("Berlin.")]
    )
    for model, prompts in [
        (first, ["Wo bin ich?", "10178 Berlin"]),
        (returning, ["In welchem Ort steht das Geraet?"]),
    ]:
        scripted_prompts = ScriptedPrompts(*prompts)
        workspace, memory = memory_plugins(memory_directory)
        agent = CaraAgent(
            model, plugins=[workspace, memory], runtime_plugins=[scripted_prompts]
        )
        asyncio.run(agent.run())
        (system_message,) = [
            message
            for message in model.requests[0].messages
            if isinstance(message, SystemMessage)
        ]
        assert "read location.txt" in system_message.text

    assert (memory_directory / "location.txt").read_text(
        encoding="utf-8"
    ) == "10178 Berlin"
    (result,) = [
        m for m in returning.requests[-1].messages if isinstance(m, ToolMessage)
    ]
    assert "10178 Berlin" in result.text

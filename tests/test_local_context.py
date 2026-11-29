import asyncio
from datetime import datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest
from doubles import ScriptedPrompts
from harnessed.models import SystemMessage, ToolMessage
from harnessed.testing import ScriptedModel, call, mount_plugin, reply

from cara.agent import CaraAgent
from cara.clock import Clock
from cara.memory import Memory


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
    profile = "Device location: 10178 Berlin\n"
    first = ScriptedModel(
        [
            call(Memory.read_memory, document="User.md"),
            reply("In welchem Ort steht das Geraet?"),
            call(Memory.write_memory, document="User.md", text=profile),
            reply("Standort gespeichert."),
        ]
    )
    returning = ScriptedModel(
        [call(Memory.read_memory, document="User.md"), reply("Berlin.")]
    )
    for model, prompts in [
        (first, ["Wo bin ich?", "10178 Berlin"]),
        (returning, ["In welchem Ort steht das Geraet?"]),
    ]:
        scripted_prompts = ScriptedPrompts(*prompts)
        memory = Memory(memory_directory)
        agent = CaraAgent(model, plugins=[memory], runtime_plugins=[scripted_prompts])
        asyncio.run(agent.run())

    assert (memory_directory / "User.md").read_text(encoding="utf-8") == profile
    assert {path.name for path in memory_directory.iterdir()} == {"User.md"}
    (result,) = [
        m for m in returning.requests[-1].messages if isinstance(m, ToolMessage)
    ]
    assert result.text == profile


def test_memory_loads_persona_and_limits_tools_to_memory_documents(tmp_path):
    memory_directory = tmp_path / "memory"
    memory_directory.mkdir()
    soul = "Use short sentences when speaking."
    notes = "- The book club picked The Hobbit for December.\n"
    (memory_directory / "Soul.md").write_text(soul, encoding="utf-8")
    (memory_directory / "location.txt").write_text("10178 Berlin\n", encoding="utf-8")
    model = ScriptedModel(
        [
            call(Memory.read_memory, document="User.md"),
            call(Memory.write_memory, document="Memory.md", text=notes),
            call("write_memory", document="other.md", text="Extra file"),
            reply("Gespeichert."),
        ]
    )
    memory = Memory(memory_directory)
    prompts = ScriptedPrompts(
        "Merk dir, dass der Buchclub im Dezember den Hobbit liest."
    )
    agent = CaraAgent(model, plugins=[memory], runtime_plugins=[prompts])

    asyncio.run(agent.run())

    request = model.requests[0]
    assert {tool.name for tool in request.tools} == {"read_memory", "write_memory"}
    (system_message,) = [m for m in request.messages if isinstance(m, SystemMessage)]
    assert soul in system_message.text
    assert "read User.md for the device location" in system_message.text
    location, saved, rejected = [
        m for m in model.requests[-1].messages if isinstance(m, ToolMessage)
    ]
    assert location.text == "Device location: 10178 Berlin\n"
    assert not saved.is_error
    assert rejected.is_error
    assert (memory_directory / "Memory.md").read_text(encoding="utf-8") == notes
    assert {path.name for path in memory_directory.iterdir()} == {
        "Soul.md",
        "Memory.md",
        "location.txt",
    }

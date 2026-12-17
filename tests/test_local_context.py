import asyncio
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest
from doubles import ScriptedPrompts, cara_host
from harnessed import Plugin
from harnessed.models import ModelRequest, SystemMessage
from harnessed.plugins import Filesystem, LocalWorkspace
from harnessed.testing import ScriptedModel, call, mount_plugin, reply

from cara import run_channels
from cara.extensions.clock import Clock
from cara.extensions.clock import plugin as clock_plugin
from cara.extensions.memory import Memory, MemoryNotes, MemoryTool
from cara.situation import Situation
from cara.threads import ThreadStore


def test_clock_resolves_date_and_weekday_across_the_date_line():
    instant = datetime.fromisoformat("2026-11-30T02:00:00+00:00")

    async def exercise():
        clock = Clock(Situation())
        async with mount_plugin(clock) as plugin:
            with patch.object(clock_plugin, "datetime") as clock_time:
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


def test_saved_location_reaches_the_system_prompt_after_restart(tmp_path):
    profile = "- Device location: 10178 Berlin (said)\n"
    first = ScriptedModel(
        [
            reply("In welchem Ort steht das Geraet?"),
            call(
                MemoryTool.memory,
                action="add",
                file="USER.md",
                content="Device location: 10178 Berlin (said)",
            ),
            reply("Standort gespeichert."),
        ]
    )
    returning = ScriptedModel([reply("Berlin.")])
    for model, prompts in [
        (first, ["Wo bin ich?", "10178 Berlin"]),
        (returning, ["In welchem Ort steht das Geraet?"]),
    ]:
        scripted_prompts = ScriptedPrompts(*prompts)
        host = _workspace_host(model, tmp_path, scripted_prompts)
        asyncio.run(run_channels(host))

    assert (tmp_path / "USER.md").read_text(encoding="utf-8") == profile
    assert "10178 Berlin" not in _system_text(first.requests[0])
    assert profile.strip() in _system_text(returning.requests[0])


def test_workspace_files_form_a_stable_system_prompt_for_every_request(tmp_path):
    files = {
        "MEMORY.md": "- The book club reads The Hobbit in December. (said)",
        "USER.md": "- Prefers short answers. (said)",
        "TOOLS.md": "- The desk lamp is called Leselampe. (said)",
        "SOUL.md": "Use short sentences when speaking.",
    }
    for name, text in files.items():
        (tmp_path / name).write_text(text, encoding="utf-8")
    model = ScriptedModel(
        [
            call(
                MemoryTool.memory,
                action="patch",
                file="MEMORY.md",
                old_text="The Hobbit",
                content="Dune",
            ),
            reply("Gespeichert."),
            reply("Kurz und knapp."),
        ]
    )
    prompts = ScriptedPrompts("Der Buchclub liest doch Dune.", "Wie antwortest du?")
    host = _workspace_host(model, tmp_path, prompts)

    asyncio.run(run_channels(host))

    system_texts = {_system_text(request) for request in model.requests}
    (system_text,) = system_texts
    positions = [
        system_text.index(f'<workspace_file name="{name}">')
        for name in ("SOUL.md", "TOOLS.md", "USER.md", "MEMORY.md")
    ]
    assert positions == sorted(positions)
    assert all(text in system_text for text in files.values())
    assert "Dune" in (tmp_path / "MEMORY.md").read_text(encoding="utf-8")


def _workspace_host(
    model: ScriptedModel, workspace: Path, prompts: ScriptedPrompts
) -> list[Plugin]:
    local_workspace = LocalWorkspace(root=workspace)
    filesystem = Filesystem()
    memory_tool = MemoryTool(MemoryNotes(workspace))
    memory = Memory(workspace)
    store = ThreadStore(workspace / "threads.sqlite3")
    return cara_host(
        model,
        plugins=[local_workspace, filesystem, memory_tool, memory],
        host_plugins=[prompts],
        thread_store=store,
    )


def _system_text(request: ModelRequest) -> str:
    (system_message,) = [
        message for message in request.messages if isinstance(message, SystemMessage)
    ]
    return system_message.text

import asyncio

from harnessed import Agent
from harnessed.models import ToolMessage, ToolStatus
from harnessed.plugins import Filesystem, LocalWorkspace, ToolOutputPreview
from harnessed.testing import ScriptedModel, call, reply

from cara.extensions.guardrails import ReadBeforeOverwrite


def test_write_file_replaces_only_a_file_read_completely(tmp_path):
    notes = tmp_path / "notes.md"
    notes.write_text("first\nsecond\n", encoding="utf-8")
    model = ScriptedModel(
        [
            call("write_file", path="notes.md", text="replaced\n"),
            call("read_file", path="notes.md", limit=5),
            call("write_file", path="notes.md", text="replaced\n"),
            call("read_file", path="notes.md"),
            call("write_file", path="notes.md", text="replaced\n"),
            call("write_file", path="new.md", text="fresh\n"),
            reply("Fertig."),
        ]
    )
    plugins = [LocalWorkspace(root=tmp_path), Filesystem(), ReadBeforeOverwrite()]
    agent = Agent(model=model, plugins=plugins)

    async def scenario():
        async with agent.session() as session:
            await session.run("Schreib die Notizen neu.")

    asyncio.run(scenario())

    results = [m for m in model.requests[-1].messages if isinstance(m, ToolMessage)]
    statuses = [result.status for result in results]
    assert statuses == [
        ToolStatus.DENIED,
        ToolStatus.OK,
        ToolStatus.DENIED,
        ToolStatus.OK,
        ToolStatus.OK,
        ToolStatus.OK,
    ]
    assert notes.read_text(encoding="utf-8") == "replaced\n"
    assert (tmp_path / "new.md").read_text(encoding="utf-8") == "fresh\n"


def test_a_preview_does_not_authorize_replacing_the_whole_file(tmp_path):
    notes = tmp_path / "notes.md"
    original = "A long note.\n" * 100
    notes.write_text(original, encoding="utf-8")
    model = ScriptedModel(
        [
            call("read_file", path="notes.md"),
            call("write_file", path="notes.md", text="replaced"),
            reply("Ich brauche den ganzen Text."),
        ]
    )
    plugins = [
        LocalWorkspace(root=tmp_path),
        Filesystem(),
        ReadBeforeOverwrite(),
        ToolOutputPreview(threshold_tokens=100),
    ]
    agent = Agent(model=model, plugins=plugins)

    asyncio.run(agent.run("Schreib die Notizen neu."))

    read, write = [m for m in model.requests[-1].messages if isinstance(m, ToolMessage)]
    assert "read_tool_output" in read.text
    assert write.status == ToolStatus.DENIED
    assert notes.read_text(encoding="utf-8") == original

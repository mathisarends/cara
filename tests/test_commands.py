import asyncio
import sys

from doubles import ScriptedPrompts
from harnessed.models import SystemMessage, ToolMessage
from harnessed.plugins import LocalWorkspace, Skills
from harnessed.testing import ScriptedModel, call, reply

from cara.agent import CaraAgent
from cara.extensions.commands import Commands


def _tool_results(model: ScriptedModel) -> list[ToolMessage]:
    return [
        message
        for message in model.requests[-1].messages
        if isinstance(message, ToolMessage)
    ]


def test_commands_run_any_program_without_an_allowlist(tmp_path):
    model = ScriptedModel(
        [
            call(Commands.run_command, argv=[sys.executable, "-c", "print('hallo')"]),
            reply("Fertig."),
        ]
    )
    workspace = LocalWorkspace(root=tmp_path)
    prompts = ScriptedPrompts("Sag hallo.")
    agent = CaraAgent(model, plugins=[workspace, Commands()], runtime_plugins=[prompts])

    asyncio.run(agent.run())

    (result,) = _tool_results(model)
    assert not result.is_error
    assert "hallo" in result.text


def test_example_skills_load_from_a_workspace_folder(example_skills):
    model = ScriptedModel([reply("Bereit.")])
    plugins = [Skills(example_skills)]
    prompts = ScriptedPrompts("Was kannst du steuern?")
    agent = CaraAgent(model, plugins=plugins, runtime_plugins=[prompts])

    asyncio.run(agent.run())

    (system_message,) = [
        message
        for message in model.requests[0].messages
        if isinstance(message, SystemMessage)
    ]
    for name in ("hue-activity", "hue-lights", "sonos", "spotify"):
        assert name in system_message.text

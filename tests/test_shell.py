import asyncio
import sys

from doubles import ScriptedPrompts, cara_host
from harnessed.models import SystemMessage, ToolMessage
from harnessed.plugins import LocalWorkspace, Shell, Skills
from harnessed.testing import ScriptedModel, call, reply

from cara import run_channels


def _tool_results(model: ScriptedModel) -> list[ToolMessage]:
    return [
        message
        for message in model.requests[-1].messages
        if isinstance(message, ToolMessage)
    ]


def test_shell_runs_any_program_without_an_allowlist(tmp_path):
    model = ScriptedModel(
        [
            call(Shell.run_command, argv=[sys.executable, "-c", "print('hallo')"]),
            reply("Fertig."),
        ]
    )
    workspace = LocalWorkspace(root=tmp_path)
    prompts = ScriptedPrompts("Sag hallo.")
    host = cara_host(model, plugins=[workspace, Shell()], host_plugins=[prompts])

    asyncio.run(run_channels(host))

    (result,) = _tool_results(model)
    assert not result.is_error
    assert "hallo" in result.text


def test_example_skills_load_from_a_workspace_folder(example_skills):
    model = ScriptedModel([reply("Bereit.")])
    plugins = [Skills(example_skills)]
    prompts = ScriptedPrompts("Was kannst du steuern?")
    host = cara_host(model, plugins=plugins, host_plugins=[prompts])

    asyncio.run(run_channels(host))

    (system_message,) = [
        message
        for message in model.requests[0].messages
        if isinstance(message, SystemMessage)
    ]
    for name in ("hue-activity", "hue-lights", "sonos", "spotify"):
        assert name in system_message.text

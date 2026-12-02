import asyncio
import sys

from doubles import ScriptedPrompts
from harnessed.models import SystemMessage, ToolMessage
from harnessed.plugins import LocalWorkspace
from harnessed.testing import ScriptedModel, call, reply

from cara.core.agent import CaraAgent
from cara.extensions.commands import Commands
from cara.extensions.hue import HueSkills
from cara.extensions.sonos import SonosSkills
from cara.extensions.spotify import SpotifySkills


def test_commands_run_only_allowed_programs(tmp_path):
    python = sys.executable
    model = ScriptedModel(
        [
            call(Commands.run_command, argv=[python, "-c", "print('hallo')"]),
            call(Commands.run_command, argv=["cmd", "/c", "echo nope"]),
            reply("Fertig."),
        ]
    )
    workspace = LocalWorkspace(root=tmp_path)
    commands = Commands(programs=[python])
    prompts = ScriptedPrompts("Sag hallo.")
    agent = CaraAgent(model, plugins=[workspace, commands], runtime_plugins=[prompts])

    asyncio.run(agent.run())

    allowed, rejected = [
        message
        for message in model.requests[-1].messages
        if isinstance(message, ToolMessage)
    ]
    assert not allowed.is_error
    assert "hallo" in allowed.text
    assert rejected.is_error
    assert "not an allowed program" in rejected.text


def test_capability_plugins_register_their_skills():
    model = ScriptedModel([reply("Bereit.")])
    plugins = [HueSkills(), SonosSkills(), SpotifySkills()]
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

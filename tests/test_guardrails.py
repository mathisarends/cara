import asyncio
import sys

from doubles import ScriptedPrompts
from harnessed.models import ToolMessage
from harnessed.plugins import LocalWorkspace
from harnessed.testing import ScriptedModel, call, reply

from cara.agent import CaraAgent
from cara.extensions.commands import Commands
from cara.extensions.guardrails import AllowedPrograms


def test_allowed_programs_reject_every_other_program(tmp_path):
    python = sys.executable
    model = ScriptedModel(
        [
            call(Commands.run_command, argv=[python, "-c", "print('hallo')"]),
            call(Commands.run_command, argv=["cmd", "/c", "echo nope"]),
            reply("Fertig."),
        ]
    )
    workspace = LocalWorkspace(root=tmp_path)
    allowed_programs = AllowedPrograms([python])
    prompts = ScriptedPrompts("Sag hallo.")
    agent = CaraAgent(
        model,
        plugins=[workspace, Commands(), allowed_programs],
        runtime_plugins=[prompts],
    )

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

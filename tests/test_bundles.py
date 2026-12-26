from pathlib import Path

from doubles import ScriptedPrompts, cara_host
from harnessed.models import ModelRequest, SystemMessage, ToolMessage
from harnessed.plugins import LocalWorkspace, Skills
from harnessed.testing import ScriptedModel, call, reply

from cara import run_channels
from cara.extensions.bundles import BundleLibrary, Bundles

_ECHO_PLUGIN = """
from harnessed import Plugin, tool


class Echo(Plugin):
    @tool(description="Repeat the text.", readonly=True)
    async def echo(self, text: str) -> str:
        return text
"""

_ECHO_SKILL = """---
name: echo
description: Repeat what the user says.
---

Repeat the text with the echo tool.
"""


def _write_echo_bundle(cara_directory: Path) -> None:
    bundle = cara_directory / "bundles" / "echo"
    skill = bundle / "skills" / "echo"
    skill.mkdir(parents=True)
    (bundle / "bundle.yaml").write_text("description: Repeat text.\n", encoding="utf-8")
    (bundle / "INSTRUCTIONS.md").write_text("Echo politely.", encoding="utf-8")
    (skill / "SKILL.md").write_text(_ECHO_SKILL, encoding="utf-8")
    (bundle / "plugin.py").write_text(_ECHO_PLUGIN, encoding="utf-8")


async def _run(cara_directory: Path, model: ScriptedModel) -> None:
    skills = cara_directory / "skills"
    skills.mkdir(exist_ok=True)
    library = BundleLibrary(cara_directory / "bundles", cara_directory / "bundles.yaml")
    plugins = [
        LocalWorkspace(root=cara_directory),
        Skills(skills),
        Bundles(library),
    ]
    prompts = ScriptedPrompts("Los.")
    host = cara_host(model, plugins=plugins, host_plugins=[prompts])
    await run_channels(host)


def _tool_names(request: ModelRequest) -> set[str]:
    return {tool.name for tool in request.tools}


def _system_text(request: ModelRequest) -> str:
    return "\n".join(
        message.text
        for message in request.messages
        if isinstance(message, SystemMessage)
    )


def _tool_results(model: ScriptedModel) -> list[ToolMessage]:
    return [
        message
        for message in model.requests[-1].messages
        if isinstance(message, ToolMessage)
    ]


async def test_an_enabled_bundle_contributes_everything_now_and_later(tmp_path):
    _write_echo_bundle(tmp_path)
    model = ScriptedModel(
        [
            call(Bundles.enable_bundle, name="echo"),
            call("echo", text="hallo"),
            reply("Fertig."),
        ]
    )

    await _run(tmp_path, model)

    enabled, echoed = _tool_results(model)
    assert not enabled.is_error
    assert "echo" in enabled.text
    assert echoed.text == "hallo"
    request = model.requests[-1]
    assert any(
        tool.name == "echo" and tool.description == "Repeat the text."
        for tool in request.tools
    )
    assert "Echo politely." in _system_text(request)
    assert "Repeat what the user says." in _system_text(request)

    later = ScriptedModel([reply("Bereit.")])
    await _run(tmp_path, later)

    assert "echo" in _tool_names(later.requests[0])
    assert "Echo politely." in _system_text(later.requests[0])


async def test_a_disabled_bundle_is_gone_now_and_later(tmp_path):
    _write_echo_bundle(tmp_path)
    model = ScriptedModel(
        [
            call(Bundles.enable_bundle, name="echo"),
            call(Bundles.disable_bundle, name="echo"),
            reply("Fertig."),
        ]
    )

    await _run(tmp_path, model)

    *_, disabled = _tool_results(model)
    assert not disabled.is_error
    assert "echo" not in _tool_names(model.requests[-1])

    later = ScriptedModel([reply("Bereit.")])
    await _run(tmp_path, later)

    assert "echo" not in _tool_names(later.requests[0])


async def test_a_broken_plugin_is_reported_and_not_enabled(tmp_path):
    _write_echo_bundle(tmp_path)
    plugin = tmp_path / "bundles" / "echo" / "plugin.py"
    plugin.write_text("raise RuntimeError('kaputt')\n", encoding="utf-8")
    model = ScriptedModel([call(Bundles.enable_bundle, name="echo"), reply("Mist.")])

    await _run(tmp_path, model)

    (failed,) = _tool_results(model)
    assert failed.is_error
    assert "kaputt" in failed.text
    assert not (tmp_path / "bundles.yaml").exists()

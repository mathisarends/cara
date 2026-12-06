import asyncio
from pathlib import Path

import pytest
from doubles import cara_host
from harnessed import Agent
from harnessed.testing import ScriptedModel

from cara.composition import conversations, create_chat_host, create_host
from cara.composition.automations import build_automation_plugins
from cara.extensions.chat import parse_chat_options
from cara.extensions.heartbeat import Heartbeat, HeartbeatTools
from cara.settings import CaraSettings


def _home_host(root: Path):
    return create_host()


def _chat_host(root: Path):
    options = parse_chat_options(["--home", str(root), "-m", "hello"])
    return create_chat_host(options)


@pytest.mark.parametrize(
    ("build_host", "heartbeat_schedule", "channel_plugin", "heartbeat_tool"),
    [
        (_home_host, '"0 8 * * *"', "VoiceTurns", True),
        (_home_host, "null", "VoiceTurns", False),
        (_chat_host, '"0 8 * * *"', "TextChat", False),
    ],
)
def test_channel_and_session_plugins(
    tmp_path,
    monkeypatch,
    build_host,
    heartbeat_schedule,
    channel_plugin,
    heartbeat_tool,
):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("OPENAI_API_KEY", "offline-composition-test")
    root = tmp_path / ".cara"
    root.mkdir()
    (root / "cara.yml").write_text(
        f"heartbeat:\n  schedule: {heartbeat_schedule}\n", encoding="utf-8"
    )

    # Host.describe() covers host plugins. Capture the real agent's description
    # at assembly time so the test needs neither microphones nor network access.
    session_plugins = set()

    def record_agent(**kwargs):
        agent = Agent(**kwargs)
        session_plugins.update(plugin.name for plugin in agent.describe().plugins)
        return agent

    monkeypatch.setattr(conversations, "Agent", record_agent)
    host = build_host(root)
    host_plugins = {plugin.name for plugin in host.describe().plugins}
    assert {channel_plugin, "Conversations", "Automations"} <= host_plugins
    assert {
        "AutomationTools",
        "AlarmTools",
        "OutputSwitching",
        "WakeWordSwitching",
    } <= session_plugins
    assert ("HeartbeatTools" in session_plugins) is heartbeat_tool


@pytest.mark.parametrize("enabled", [True, False])
def test_heartbeat_tool_and_service_are_enabled_together(tmp_path, enabled):
    settings = CaraSettings()
    plugins = build_automation_plugins(
        tmp_path, settings, None, enable_heartbeat=enabled
    )
    model = ScriptedModel([])
    host = cara_host(model, host_plugins=list(plugins.host_plugins))

    async def inspect():
        async with host:
            return host.get(Heartbeat)

    heartbeat = asyncio.run(inspect())
    assert (heartbeat is not None) is enabled
    assert any(isinstance(tool, HeartbeatTools) for tool in plugins.tools) is enabled


@pytest.mark.parametrize(
    ("cara_yml", "enabled"), [("commands: {language: de}", True), ("", False)]
)
def test_direct_commands_are_built_only_with_their_cara_yml_section(
    tmp_path, monkeypatch, cara_yml, enabled
):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("OPENAI_API_KEY", "offline-composition-test")
    root = tmp_path / ".cara"
    root.mkdir()
    (root / "cara.yml").write_text(cara_yml, encoding="utf-8")

    host = create_host()

    host_plugins = {plugin.name for plugin in host.describe().plugins}
    command_plugins = {"PhraseCommands", "OutputCommands", "ClockCommands"}
    assert host_plugins & command_plugins == (command_plugins if enabled else set())

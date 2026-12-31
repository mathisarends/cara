import asyncio
import subprocess
import sys
from pathlib import Path

import pytest
from harnessed import Agent
from harnessed.testing import ScriptedModel

from cara.automations.heartbeat import Heartbeat, HeartbeatChecks
from cara.chat import parse_chat_options
from cara.composition import conversations, create_chat_host, create_host
from cara.composition.automations import build_automation_plugins
from cara.settings import CaraSettings, load_settings

_HOME_PLUGINS = frozenset(
    {
        "OpenAILive",
        "VoiceTurns",
        "WakeWordActivation",
        "Earcons",
        "Devices",
        "EchoCancellation",
        "SettingsReload",
        "Dreaming",
        "SkillReview",
    }
)
_CHAT_PLUGINS = frozenset({"TextChat"})


def _home_host(root: Path):
    return create_host()


def test_chat_help_without_tracing_extra():
    command = (
        "import runpy, sys\n"
        "sys.modules['opentelemetry.sdk'] = None\n"
        "sys.modules['opentelemetry.exporter'] = None\n"
        "runpy.run_module('cara', run_name='__main__')\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", command, "chat", "--help"],
        text=True,
        capture_output=True,
        check=True,
        timeout=90,
    )
    assert "python -m cara chat" in result.stdout


def _chat_host(root: Path):
    options = parse_chat_options(["--home", str(root), "-m", "hello"])
    return create_chat_host(options)


def test_text_chat_needs_no_live_camera(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "offline-composition-test")
    (tmp_path / "cara.yml").write_text(
        "openai_live: {video: true}\ncamera: null\n", encoding="utf-8"
    )
    plugins = {type(plugin).__name__ for plugin in _chat_host(tmp_path)}
    assert "TextChat" in plugins
    assert plugins.isdisjoint({"OpenAILive", "VoiceTurns", "CameraRecording"})


@pytest.mark.parametrize(
    (
        "build_host",
        "heartbeat_schedule",
        "channel_plugins",
        "heartbeat_tool",
        "beat_sync",
    ),
    [
        (_home_host, '"0 8 * * *"', _HOME_PLUGINS, True, False),
        (_home_host, "null", _HOME_PLUGINS, False, True),
        (_chat_host, '"0 8 * * *"', _CHAT_PLUGINS, False, True),
    ],
)
async def test_channel_and_session_plugins(
    tmp_path,
    monkeypatch,
    build_host,
    heartbeat_schedule,
    channel_plugins,
    heartbeat_tool,
    beat_sync,
):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("OPENAI_API_KEY", "offline-composition-test")
    root = tmp_path / ".cara"
    root.mkdir()
    configuration = f"heartbeat:\n  schedule: {heartbeat_schedule}\n"
    configuration += "hue_beatsync: {}\n" if beat_sync else ""
    (root / "cara.yml").write_text(configuration, encoding="utf-8")

    conversation_agents: list[Agent] = []

    def record_agent(**kwargs):
        agent = Agent(**kwargs)
        conversation_agents.append(agent)
        return agent

    monkeypatch.setattr(conversations, "Agent", record_agent)
    host = build_host(root)
    host_plugins = {type(plugin).__name__ for plugin in host}
    (agent,) = conversation_agents
    session_plugins = {plugin.name for plugin in agent.describe().plugins}
    assert {"Conversations", "Automations"} <= host_plugins
    assert host_plugins & (_HOME_PLUGINS | _CHAT_PLUGINS) == channel_plugins
    assert ("HeartbeatChecks" in host_plugins) is heartbeat_tool
    assert {
        "AutomationTools",
        "AlarmTools",
        "OutputSwitching",
        "WakeWordSwitching",
    } <= session_plugins
    assert ("HeartbeatTools" in session_plugins) is heartbeat_tool

    async with asyncio.timeout(10), agent.session() as session:
        tools = {name: tool.description for name, tool in session.tools.items()}

    assert {"web_search", "weather_forecast", "find_place"} <= tools.keys()
    assert ("start_hue_music_sync" in tools) is beat_sync
    assert {"switch_model", "start_background_task", "list_threads"} <= tools.keys()
    assert not [name for name, description in tools.items() if not description.strip()]


@pytest.mark.parametrize("enabled", [True, False])
async def test_heartbeat_tool_and_service_are_enabled_together(tmp_path, enabled):
    settings = CaraSettings()
    plugins = build_automation_plugins(
        tmp_path,
        settings,
        None,
        enable_heartbeat=enabled,
        enable_sensors=False,
    )
    model = ScriptedModel([])
    agent = Agent(model=model, plugins=plugins.tools)

    async with asyncio.timeout(5), agent.session() as session:
        heartbeat = session.scope.get(Heartbeat)
        has_tool = "heartbeat_status" in session.tools

    assert (heartbeat is not None) is enabled
    assert has_tool is enabled
    assert (
        any(isinstance(plugin, HeartbeatChecks) for plugin in plugins.host_plugins)
        is enabled
    )


@pytest.mark.parametrize(
    ("sensors", "enabled", "offered"),
    [
        ("{motion: hall/pir}", True, True),
        ("{motion: hall/pir}", False, False),
        ("{}", True, False),
    ],
)
async def test_only_a_host_that_hears_sensors_offers_room_triggers(
    tmp_path, sensors, enabled, offered
):
    path = tmp_path / "cara.yml"
    path.write_text(
        "rooms:\n"
        "  office: {name: Office, microphones: [local], speech_output: local}\n"
        f"  hall: {{name: Hall, sensors: {sensors}}}\n",
        encoding="utf-8",
    )
    settings = load_settings(path)
    plugins = build_automation_plugins(
        tmp_path, settings, None, enable_heartbeat=False, enable_sensors=enabled
    )
    agent = Agent(model=ScriptedModel([]), plugins=plugins.tools)

    async with asyncio.timeout(5), agent.session() as session:
        assert ("when_room_entered" in session.tools) is offered

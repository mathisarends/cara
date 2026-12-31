import asyncio
import subprocess
import sys
from pathlib import Path

import pytest
from harnessed import Agent
from harnessed.testing import ScriptedModel

from cara.automations.heartbeat import Heartbeat, HeartbeatChecks
from cara.composition import conversations, create_host
from cara.composition.automations import build_automation_plugins
from cara.settings import CaraSettings
from cara.voice.recording import ConversationRecording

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


def test_help_without_tracing_extra():
    command = (
        "import runpy, sys\n"
        "sys.modules['opentelemetry.sdk'] = None\n"
        "sys.modules['opentelemetry.exporter'] = None\n"
        "runpy.run_module('cara', run_name='__main__')\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", command, "--help"],
        text=True,
        capture_output=True,
        check=True,
        timeout=90,
    )
    assert "wake word" in result.stdout


def test_missing_voice_profile_never_falls_back_to_full_voice_access(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("OPENAI_API_KEY", "offline-composition-test")
    root = tmp_path / ".cara"
    root.mkdir()
    (root / "cara.yml").write_text("voice_id: {name: Alex}\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Enroll first"):
        create_host()


def test_recording_requires_explicit_opt_in_on_the_voice_host(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("OPENAI_API_KEY", "offline-composition-test")
    root = tmp_path / ".cara"
    root.mkdir()
    assert not any(isinstance(p, ConversationRecording) for p in create_host())

    (root / "cara.yml").write_text(
        "audio: {record_conversations: true}\n", encoding="utf-8"
    )
    assert any(isinstance(p, ConversationRecording) for p in create_host())


@pytest.mark.parametrize(
    ("heartbeat_schedule", "heartbeat_tool", "beat_sync"),
    [('"0 8 * * *"', True, False), ("null", False, True)],
)
async def test_channel_and_session_plugins(
    tmp_path, monkeypatch, heartbeat_schedule, heartbeat_tool, beat_sync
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
    host = create_host()
    host_plugins = {type(plugin).__name__ for plugin in host}
    (agent,) = conversation_agents
    session_plugins = {plugin.name for plugin in agent.describe().plugins}
    assert {"ConversationHost", "Automations"} <= host_plugins
    assert host_plugins >= _HOME_PLUGINS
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
    assert {
        "switch_model",
        "start_background_task",
        "list_conversations",
    } <= tools.keys()
    assert not [name for name, description in tools.items() if not description.strip()]


@pytest.mark.parametrize("enabled", [True, False])
async def test_heartbeat_tool_and_service_are_enabled_together(tmp_path, enabled):
    schedule = "0 8 * * *" if enabled else None
    settings = CaraSettings.model_validate({"heartbeat": {"schedule": schedule}})
    plugins = build_automation_plugins(tmp_path, settings, None)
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

import asyncio
from pathlib import Path

import pytest
from harnessed import Agent
from harnessed.testing import ScriptedModel

from cara.composition import conversations, create_chat_host, create_host
from cara.composition.automations import build_automation_plugins
from cara.extensions.chat import parse_chat_options
from cara.extensions.heartbeat import Heartbeat, HeartbeatChecks
from cara.extras import Extra, installed
from cara.settings import CaraSettings


def _home_host(root: Path):
    return create_host()


@pytest.mark.parametrize(
    ("section", "backend", "recognizer"),
    [
        ("", "SpokenConversation", "SpeechToText"),
        ("openai_transcription: {}", "SpokenConversation", "OpenAITranscription"),
        pytest.param(
            "openai_live: {}",
            "OpenAILive",
            None,
            marks=pytest.mark.skipif(
                not installed(Extra.OPENAI_LIVE),
                reason="Requires the openai-live extra",
            ),
        ),
    ],
)
def test_voice_backend_selection(tmp_path, monkeypatch, section, backend, recognizer):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("OPENAI_API_KEY", "offline-composition-test")
    root = tmp_path / ".cara"
    root.mkdir()
    (root / "cara.yml").write_text(section, encoding="utf-8")

    plugins = [type(plugin).__name__ for plugin in create_host()]
    assert [
        name for name in plugins if name in {"SpokenConversation", "OpenAILive"}
    ] == [backend]
    assert {"VoiceTurns", "WakeWordActivation", "EchoCancellation", "Earcons"} <= set(
        plugins
    )
    pipeline = {
        "Deepgram",
        "TextToSpeech",
        "SpokenAcknowledgements",
        "SpeechToText",
        "OpenAITranscription",
    }
    expected = (
        {"Deepgram", "TextToSpeech", "SpokenAcknowledgements", recognizer}
        if recognizer
        else set()
    )
    assert pipeline.intersection(plugins) == expected


def _chat_host(root: Path):
    options = parse_chat_options(["--home", str(root), "-m", "hello"])
    return create_chat_host(options)


@pytest.mark.parametrize(
    (
        "build_host",
        "heartbeat_schedule",
        "channel_plugin",
        "heartbeat_tool",
        "beat_sync",
    ),
    [
        (_home_host, '"0 8 * * *"', "VoiceTurns", True, False),
        (_home_host, "null", "VoiceTurns", False, True),
        (_chat_host, '"0 8 * * *"', "TextChat", False, True),
    ],
)
def test_channel_and_session_plugins(
    tmp_path,
    monkeypatch,
    build_host,
    heartbeat_schedule,
    channel_plugin,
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
    assert {channel_plugin, "Conversations", "Automations"} <= host_plugins
    assert {
        "AutomationTools",
        "AlarmTools",
        "OutputSwitching",
        "WakeWordSwitching",
    } <= session_plugins
    assert ("HeartbeatTools" in session_plugins) is heartbeat_tool

    async def inspect_tools():
        async with asyncio.timeout(10), agent.session() as session:
            return {name: tool.description for name, tool in session.tools.items()}

    tools = asyncio.run(inspect_tools())
    assert ("start_hue_music_sync" in tools) is beat_sync
    assert {"switch_model", "start_background_task", "list_threads"} <= tools.keys()
    assert not [name for name, description in tools.items() if not description.strip()]


@pytest.mark.parametrize("enabled", [True, False])
def test_heartbeat_tool_and_service_are_enabled_together(tmp_path, enabled):
    settings = CaraSettings()
    plugins = build_automation_plugins(
        tmp_path, settings, None, enable_heartbeat=enabled
    )
    model = ScriptedModel([])
    agent = Agent(model=model, plugins=plugins.tools)

    async def inspect():
        async with asyncio.timeout(5), agent.session() as session:
            return session.scope.get(Heartbeat), "heartbeat_status" in session.tools

    heartbeat, has_tool = asyncio.run(inspect())
    assert (heartbeat is not None) is enabled
    assert has_tool is enabled
    assert (
        any(isinstance(plugin, HeartbeatChecks) for plugin in plugins.host_plugins)
        is enabled
    )

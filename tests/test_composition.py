import asyncio
from datetime import timedelta
from functools import partial
from pathlib import Path

import pytest
from harnessed import Agent
from harnessed.models import ToolMessage
from harnessed.testing import ScriptedModel, call, reply

from cara import run_channels
from cara.composition import conversations, create_chat_host, create_host
from cara.composition.automations import build_automation_plugins
from cara.composition.devices import build_device_routing
from cara.extensions.chat import ChatTerminal, TextChat, parse_chat_options
from cara.extensions.heartbeat import Heartbeat, HeartbeatChecks
from cara.llms import SwitchableModel
from cara.settings import CaraSettings, load_settings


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
    assert {"switch_model", "start_background_task", "list_threads"} <= tools.keys()
    assert "search_tools" not in tools
    assert not [name for name, description in tools.items() if not description.strip()]


def test_tool_search_opt_in_reveals_management_tools_on_demand(tmp_path, monkeypatch):
    path = tmp_path / "cara.yml"
    path.write_text("tool_search: true\n", encoding="utf-8")
    settings = load_settings(path)
    model = ScriptedModel(
        [
            call("search_tools", queries=["wake word"]),
            call("list_wake_words"),
            reply("Hey Jarvis."),
        ]
    )
    offline_model = partial(SwitchableModel, model_factory=lambda _: model)
    monkeypatch.setattr(conversations, "SwitchableModel", offline_model)
    workspace = conversations.build_workspace(tmp_path, settings)
    devices = build_device_routing(tmp_path, settings)
    sessions = conversations.build_conversations(settings, workspace, devices, ())
    terminal = ChatTerminal(
        ("Welche Weckwörter kennst du?", "/prompt"), interactive=False
    )
    request_path = tmp_path / "last-request.md"
    chat = TextChat(terminal, request_path=request_path, wait=timedelta(0))

    asyncio.run(asyncio.wait_for(run_channels([sessions, chat]), 10))

    first, found, called = model.requests
    assert first.tool_search is not None
    assert first.revealed_tools == ()
    direct = {tool.name for tool in first.tools if not tool.deferred}
    assert {"web_search", "set_output_volume", "load_skill"} <= direct
    assert "list_wake_words" in found.revealed_tools
    result = called.messages[-1]
    assert isinstance(result, ToolMessage)
    assert not result.is_error
    assert "hey_jarvis" in result.text
    saved = request_path.read_text(encoding="utf-8")
    assert '-> search_tools {"queries": ["wake word"]}' in saved
    assert "list_wake_words:" in saved
    assert "skill_manage (schema deferred)" in saved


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

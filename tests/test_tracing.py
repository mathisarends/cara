import asyncio
import json
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from doubles import Calculator, cara_host
from harnessed import Agent
from harnessed.testing import ScriptedModel, call, reply

from cara import run_channels
from cara.chat import ChatTerminal, TextChat
from cara.conversations import ConversationStore
from cara.tracing import Tracing, TracingSettings

_TIMEOUT_SECONDS = 5


@pytest.fixture
def tracing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Tracing:
    monkeypatch.setenv("WEATHER_API_KEY", "sk-weather-1234")
    settings = TracingSettings(turn_log=True)
    return Tracing(settings, tmp_path)


async def test_turn_log_keeps_the_full_context_of_every_model_call(tracing, tmp_path):
    model = ScriptedModel([call(Calculator.add, left=2, right=3), reply("Five.")])

    await _run_agent_turn(model, tracing, "What is two plus three?")

    (line,) = _logged_lines(tracing, tmp_path)
    assert line["voice"] is None
    (turn,) = line["agent_turns"]
    assert turn["outcome"] == "completed"
    assert turn["output"]["content"] == "Five."
    first, second = turn["model_calls"]
    (requested,) = first["response"]["tool_calls"]
    assert requested["name"] == "add"
    assert first["tools"] == [tool.name for tool in model.requests[0].tools]
    assert second["messages"] == [
        {"role": "system", "content": "You are Cara."},
        {"role": "user", "content": "What is two plus three?"},
        {"role": "assistant", "content": "", "tool_calls": [requested]},
        {"role": "tool", "content": "5", "tool_call_id": requested["id"]},
    ]
    (tool_call,) = turn["tool_calls"]
    assert tool_call["tool"] == "add"
    assert tool_call["arguments"] == {"left": 2, "right": 3}
    assert tool_call["result"] == "5"


async def test_turn_log_redacts_secrets_from_the_environment(tracing, tmp_path):
    model = ScriptedModel([reply("Your key is sk-weather-1234.")])

    await _run_agent_turn(model, tracing, "Which key is sk-weather-1234?")

    (line,) = _logged_lines(tracing, tmp_path)
    assert "sk-weather-1234" not in json.dumps(line)
    (turn,) = line["agent_turns"]
    assert turn["output"]["content"] == "Your key is [redacted]."


async def test_a_chat_turn_links_the_dialogue_to_what_the_model_saw(tracing, tmp_path):
    model = ScriptedModel([reply("Es ist zwölf.")])
    terminal = ChatTerminal(("Wie spät ist es?",), interactive=False)
    text_chat = TextChat(
        terminal, request_path=tmp_path / "last-request.md", wait=timedelta(0)
    )
    conversation_store = ConversationStore(tmp_path / "conversations.sqlite3")
    host = cara_host(
        model,
        plugins=[tracing.agent_tracer()],
        host_plugins=[tracing.runtime_tracer(), text_chat],
        conversation_store=conversation_store,
    )

    async with asyncio.timeout(_TIMEOUT_SECONDS):
        await run_channels(host)

    (line,) = _logged_lines(tracing, tmp_path)
    voice = line["voice"]
    assert voice["transcript"] == "Wie spät ist es?"
    assert voice["spoken_text"] == "Es ist zwölf."
    assert voice["initiated_by"] == "user"
    assert voice["first_text_ms"] is not None
    (agent_turn,) = line["agent_turns"]
    assert agent_turn["session_id"] == voice["session_id"]
    (model_call,) = agent_turn["model_calls"]
    question = {"role": "user", "content": "Wie spät ist es?"}
    assert question in model_call["messages"]
    assert model_call["response"] == {"role": "assistant", "content": "Es ist zwölf."}


async def _run_agent_turn(model: ScriptedModel, tracing: Tracing, prompt: str) -> None:
    plugins = (Calculator(), tracing.agent_tracer())
    agent = Agent(model=model, plugins=plugins, instructions="You are Cara.")

    async with asyncio.timeout(_TIMEOUT_SECONDS), agent.session() as session:
        await session.run(prompt)


def _logged_lines(tracing: Tracing, directory: Path) -> list[dict[str, Any]]:
    tracing.flush()
    (log,) = directory.glob("turns-*.jsonl")
    lines = log.read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines]

import asyncio
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from doubles import Calculator
from harnessed import Agent
from harnessed.integrations.opentelemetry import OpenTelemetryTracer
from harnessed.testing import ScriptedModel, call, reply

from cara.extensions.tracing import TracingSettings, create_tracer

_TIMEOUT_SECONDS = 5


@pytest.fixture
def tracer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[OpenTelemetryTracer]:
    monkeypatch.setenv("WEATHER_API_KEY", "sk-weather-1234")
    settings = TracingSettings(turn_log=True)
    tracer = create_tracer(settings, tmp_path)
    yield tracer
    tracer.tracer_provider.shutdown()


def test_turn_log_keeps_the_full_context_of_every_model_call(tracer, tmp_path):
    model = ScriptedModel([call(Calculator.add, left=2, right=3), reply("Five.")])

    _run_turn(model, tracer, "What is two plus three?")

    (turn,) = _logged_turns(tracer, tmp_path)
    assert turn["outcome"] == "completed"
    assert turn["output"]["content"] == "Five."
    first, second = turn["model_calls"]
    assert first["response"]["tool_calls"][0]["name"] == "add"
    assert second["messages"] == [
        {"role": "system", "content": "You are Cara."},
        {"role": "user", "content": "What is two plus three?"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [first["response"]["tool_calls"][0]],
        },
        {
            "role": "tool",
            "content": "5",
            "tool_call_id": first["response"]["tool_calls"][0]["id"],
        },
    ]
    (tool_call,) = turn["tool_calls"]
    assert tool_call["tool"] == "add"
    assert tool_call["arguments"] == {"left": 2, "right": 3}
    assert tool_call["result"] == "5"


def test_turn_log_redacts_secrets_from_the_environment(tracer, tmp_path):
    model = ScriptedModel([reply("Your key is sk-weather-1234.")])

    _run_turn(model, tracer, "Which key is sk-weather-1234?")

    (turn,) = _logged_turns(tracer, tmp_path)
    logged = json.dumps(turn)
    assert "sk-weather-1234" not in logged
    assert turn["output"]["content"] == "Your key is [redacted]."


def _run_turn(model: ScriptedModel, tracer: OpenTelemetryTracer, prompt: str) -> None:
    agent = Agent(
        model=model, plugins=(Calculator(), tracer), instructions="You are Cara."
    )

    async def scenario() -> None:
        async with agent.session() as session:
            await session.run(prompt)

    asyncio.run(asyncio.wait_for(scenario(), _TIMEOUT_SECONDS))


def _logged_turns(tracer: OpenTelemetryTracer, directory: Path) -> list[dict[str, Any]]:
    tracer.tracer_provider.force_flush()
    (log,) = directory.glob("turns-*.jsonl")
    lines = log.read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines]

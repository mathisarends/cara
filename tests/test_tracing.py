import asyncio
import json
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any

import pytest
from doubles import Calculator, MemoryRecorder, TextSynthesizer, TextTranscriber
from harnessed import Agent, Plugin, hook
from harnessed.kernel import Emit, Scope
from harnessed.testing import ScriptedModel, call, reply

from cara import LiveThread
from cara.audio import AudioFormat, AudioFrame
from cara.extensions.tracing import Tracing, TracingSettings
from cara.voice import ActivationKind, RecordingRole
from cara.voice import spoken as backend

_TIMEOUT_SECONDS = 5


@pytest.fixture
def tracing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Tracing:
    monkeypatch.setenv("WEATHER_API_KEY", "sk-weather-1234")
    settings = TracingSettings(turn_log=True)
    return Tracing(settings, tmp_path)


def test_turn_log_keeps_the_full_context_of_every_model_call(tracing, tmp_path):
    model = ScriptedModel([call(Calculator.add, left=2, right=3), reply("Five.")])

    _run_agent_turn(model, tracing, "What is two plus three?")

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


def test_turn_log_redacts_secrets_from_the_environment(tracing, tmp_path):
    model = ScriptedModel([reply("Your key is sk-weather-1234.")])

    _run_agent_turn(model, tracing, "Which key is sk-weather-1234?")

    (line,) = _logged_lines(tracing, tmp_path)
    assert "sk-weather-1234" not in json.dumps(line)
    (turn,) = line["agent_turns"]
    assert turn["output"]["content"] == "Your key is [redacted]."


def test_a_voice_turn_links_its_audio_to_what_the_model_saw(tracing, tmp_path):
    recorder = MemoryRecorder()

    async def converse() -> backend.TurnRef:
        model = ScriptedModel(["Es ist zwölf."])
        agent = Agent(model=model, plugins=[tracing.agent_tracer()])
        live_thread = LiveThread(agent)
        turns = backend.SpokenTurns(
            AudioFormat(),
            TextTranscriber(),
            TextSynthesizer(),
            live_thread,
            1,
            recorder=recorder,
        )
        async with AsyncExitStack() as resources:
            resources.push_async_callback(live_thread.close)
            resources.push_async_callback(turns.close)
            audio = turns.output_audio()
            request = backend.StartTurn(ActivationKind.WAKE_WORD, room_id="office")
            turn = (await turns.start_turn(request)).turn
            question = AudioFrame(0, "Wie spät ist es?".encode())
            await turns.send_input(turn, question)
            answer = backend.BackendAudioFrame(turn, "Es ist zwölf.".encode())
            assert await anext(audio) == answer
            assert await anext(audio) == backend.BackendAudioEnd(turn)
            await turns.playback_completed(turn)
            return turn

    turns: list[backend.TurnRef] = []

    async def run() -> None:
        # Cara's voice loop runs in a hook of the runtime scope, as here.
        conversation = _Conversation(converse, turns)
        async with asyncio.timeout(_TIMEOUT_SECONDS), Scope() as scope:
            await scope.install([tracing.runtime_tracer(), conversation], strict=True)
            await scope.dispatch(_Converse())

    asyncio.run(run())
    (turn,) = turns

    (line,) = _logged_lines(tracing, tmp_path)
    voice = line["voice"]
    assert voice["turn_id"] == str(turn.id)
    assert voice["room_id"] == "office"
    assert voice["transcript"] == "Wie spät ist es?"
    assert voice["user_audio"] == f"memory://{turn.id}/user.wav"
    assert voice["spoken_text"] == "Es ist zwölf."
    assert voice["assistant_audio"] == f"memory://{turn.id}/assistant.wav"
    (agent_turn,) = line["agent_turns"]
    assert agent_turn["session_id"] == voice["thread_id"]
    (model_call,) = agent_turn["model_calls"]
    question = {"role": "user", "content": "Wie spät ist es?"}
    assert question in model_call["messages"]
    assert model_call["response"] == {"role": "assistant", "content": "Es ist zwölf."}
    assert voice["first_audio_ms"] is not None
    roles = {recording.role for recording in recorder.recordings}
    assert roles == {RecordingRole.USER, RecordingRole.ASSISTANT}


class _Converse(Emit):
    pass


class _Conversation(Plugin):
    def __init__(
        self,
        converse: Callable[[], Awaitable[backend.TurnRef]],
        turns: list[backend.TurnRef],
    ) -> None:
        super().__init__()
        # Passed in, since harnessed activates its own instance from these arguments.
        self._converse = converse
        self._turns = turns

    @hook(_Converse)
    async def _run(self, event: _Converse) -> None:
        turn = await self._converse()
        self._turns.append(turn)


def _run_agent_turn(model: ScriptedModel, tracing: Tracing, prompt: str) -> None:
    plugins = (Calculator(), tracing.agent_tracer())
    agent = Agent(model=model, plugins=plugins, instructions="You are Cara.")

    async def scenario() -> None:
        async with agent.session() as session:
            await session.run(prompt)

    asyncio.run(asyncio.wait_for(scenario(), _TIMEOUT_SECONDS))


def _logged_lines(tracing: Tracing, directory: Path) -> list[dict[str, Any]]:
    tracing.flush()
    (log,) = directory.glob("turns-*.jsonl")
    lines = log.read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines]

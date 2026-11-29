import asyncio
from collections.abc import AsyncGenerator, AsyncIterator

from doubles import CHUNK, Calculator, FakeAudioDevices, ManualActivationSource
from harnessed.kernel import PluginBase, hook
from harnessed.models import ToolMessage
from harnessed.testing import ScriptedModel, call, reply
from vocalbin.deepgram import events

from cara.activation import ListenActivation
from cara.activation.hooks import CollectVoiceInputs
from cara.agent import CaraAgent
from cara.config import CaraConfig
from cara.lifecycle import (
    AssistantSpeechCompleted,
    AssistantToolCompleted,
    AssistantToolStarted,
    SessionStarted,
    UserTurnStarted,
)
from cara.plugins.text import Terminal
from cara.profiles import voice_plugins


def test_terminal_uses_the_supplied_model_and_tool(monkeypatch, capsys):
    prompts = iter(("What is two plus three?", "/exit"))
    monkeypatch.setattr("builtins.input", lambda _: next(prompts))
    model = ScriptedModel([call(Calculator.add, left=2, right=3), reply("Five.")])
    terminal = Terminal()
    calculator = Calculator()
    agent = CaraAgent(model, plugins=[terminal, calculator])

    asyncio.run(agent.run())

    assert capsys.readouterr().out == "Five.\n"
    (result,) = [m for m in model.requests[1].messages if isinstance(m, ToolMessage)]
    assert result.text == "5"


def test_voice_profile_streams_only_spoken_text_and_closes_devices(monkeypatch):
    devices = FakeAudioDevices()
    activation = ManualActivationSource()
    tool_activity = []
    closed = []
    phrases = []

    class Capture:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            closed.append("recognition")

        async def stream(self, audio: AsyncIterator[bytes]):
            async for frame in audio:
                assert frame == CHUNK
                fields = {
                    "request_id": "test",
                    "turn_index": 0,
                    "end_of_turn_confidence": 0.9,
                }
                yield events.TurnUpdate(transcript="partial", **fields)
                yield events.TurnEagerEnd(transcript="tentative", **fields)
                yield events.TurnEnd(transcript="What is two plus three?", **fields)
                return

    class Speaker:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            closed.append("synthesis")

        async def connect(self):
            pass

        async def stream_incremental(
            self, text: AsyncIterator[str]
        ) -> AsyncGenerator[bytes]:
            async for phrase in text:
                phrases.append(phrase)
                yield CHUNK

    class Button(PluginBase):
        @hook(CollectVoiceInputs)
        def _register(self, event):
            event.activations.append(activation)

        @hook(SessionStarted)
        def _press(self, event):
            activation.activate(ListenActivation())

        @hook(UserTurnStarted)
        def _speak(self, event):
            if not phrases:
                devices.input.emit(CHUNK)

        @hook(AssistantToolStarted, AssistantToolCompleted)
        def _record(self, event):
            tool_activity.append((type(event), event.name))

        @hook(AssistantSpeechCompleted)
        def _finish(self, event):
            activation.end()

    monkeypatch.setattr("cara.profiles.LocalDevices", lambda: devices)
    monkeypatch.setattr(
        "cara.plugins.deepgram.StreamingSpeechToText", lambda **_: Capture()
    )
    monkeypatch.setattr("cara.plugins.deepgram.TextToSpeech", lambda **_: Speaker())
    settings = CaraConfig.model_validate(
        {
            "activation": {"wake_word": {"enabled": False}},
            "barge_in": {"type": "disabled"},
            "audio": {"echo_cancellation": {"enabled": False}},
        }
    )
    model = ScriptedModel(
        [call(Calculator.add, left=2, right=3), reply("Five.", reasoning="private")]
    )
    button = Button()
    calculator = Calculator()
    plugins = voice_plugins(settings)
    agent = CaraAgent(model, plugins=[button, *plugins, calculator])

    async def run():
        async with asyncio.timeout(5):
            await agent.run()

    asyncio.run(run())

    assert phrases == ["Five."]
    assert devices.output.chunks == [CHUNK]
    assert tool_activity == [
        (AssistantToolStarted, "add"),
        (AssistantToolCompleted, "add"),
    ]
    assert closed == ["synthesis", "recognition"]
    assert devices.input.stop_calls == devices.output.stop_calls == 1

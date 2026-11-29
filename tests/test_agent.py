import asyncio
from collections.abc import AsyncGenerator, AsyncIterator

from doubles import CHUNK, Calculator, FakeAudioDevices, ManualActivationSource
from harnessed import Plugin, Skill, SkillSource
from harnessed.kernel import PluginBase, hook
from harnessed.models import ToolMessage
from harnessed.skills.tools import SkillTools
from harnessed.testing import ScriptedModel, call, reply
from vocalbin.deepgram import events

from cara.agent import CaraAgent
from cara.audio.plugin import BufferedAudio, Devices
from cara.speech.deepgram import DeepgramRecognition, DeepgramSynthesis
from cara.terminal import Terminal
from cara.voice import SpokenConversation, VoiceTurns
from cara.voice.activation import ListenActivation
from cara.voice.hooks import CollectVoiceInputs
from cara.voice.lifecycle import (
    AssistantSpeechCompleted,
    AssistantToolCompleted,
    AssistantToolStarted,
    SessionStarted,
    UserTurnStarted,
)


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


def test_terminal_loads_a_skill_contributed_by_a_plugin(tmp_path, monkeypatch, capsys):
    skill_dir = tmp_path / "greetings"
    skill_dir.mkdir()
    (skill_dir / "SKILL.md").write_text(
        "---\nname: greetings\ndescription: Find the local greeting.\n---\n"
        "Use greeting.txt for the greeting.\n",
        encoding="utf-8",
    )
    (skill_dir / "greeting.txt").write_text("Moin!", encoding="utf-8")

    class Greetings(Plugin):
        def skills(self) -> list[SkillSource]:
            skill = Skill.from_dir(skill_dir)
            return [skill]

    prompts = iter(("What is the local greeting?", "/exit"))
    monkeypatch.setattr("builtins.input", lambda _: next(prompts))
    model = ScriptedModel(
        [
            call(SkillTools.load_skill, name="greetings"),
            call(SkillTools.read_skill_file, name="greetings", path="greeting.txt"),
            reply("Moin!"),
        ]
    )
    terminal = Terminal()
    greetings = Greetings()
    agent = CaraAgent(model, plugins=[terminal, greetings])

    asyncio.run(agent.run())

    assert capsys.readouterr().out == "Moin!\n"
    loaded, resource = [
        message
        for message in model.requests[-1].messages
        if isinstance(message, ToolMessage)
    ]
    assert "Use greeting.txt for the greeting." in loaded.text
    assert resource.text == "Moin!"


def test_voice_plugins_stream_only_spoken_text_and_close_devices(monkeypatch):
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

    monkeypatch.setattr(
        "cara.speech.deepgram.plugin.StreamingSpeechToText", lambda **_: Capture()
    )
    monkeypatch.setattr("cara.speech.deepgram.plugin.TextToSpeech", lambda **_: Speaker())
    model = ScriptedModel(
        [call(Calculator.add, left=2, right=3), reply("Five.", reasoning="private")]
    )
    button = Button()
    calculator = Calculator()
    audio_devices = Devices(devices)
    buffered_audio = BufferedAudio()
    recognition = DeepgramRecognition(model="flux-general-multi")
    synthesis = DeepgramSynthesis(model="aura-2-viktoria-de")
    conversation = SpokenConversation(speech_start_timeout=8.0)
    turns = VoiceTurns()
    agent = CaraAgent(
        model,
        plugins=[
            audio_devices,
            buffered_audio,
            recognition,
            synthesis,
            conversation,
            turns,
            button,
            calculator,
        ],
    )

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

import asyncio
from collections.abc import AsyncGenerator, AsyncIterator
from typing import Any

import pytest
from doubles import (
    CHUNK,
    Calculator,
    FakeAudioDevices,
    ManualActivationSource,
    ScriptedPrompts,
    cara_host,
)
from harnessed import Plugin, Skill, SkillSource, SkillTools, hook
from harnessed.models import ToolMessage
from harnessed.testing import ScriptedModel, call, reply
from vocalbin import AudioFormat, Connectable, Encoding, SpeechStream, Stream, events
from vocalbin.deepgram import events as deepgram_events

from cara import run_channels
from cara.audio import BufferedAudio
from cara.extensions.deepgram import Deepgram
from cara.extensions.deepgram import plugin as deepgram_plugin
from cara.speech import SpeechToText, TextToSpeech
from cara.voice import (
    CollectVoiceInputs,
    ListenActivation,
    SpokenConversation,
    VoiceTurns,
)
from cara.voice.lifecycle import (
    AssistantSpeechCompleted,
    AssistantToolCompleted,
    AssistantToolStarted,
    SessionStarted,
    UserTurnStarted,
)


def test_agent_uses_the_supplied_model_and_tool():
    replies: list[str] = []
    prompts = ScriptedPrompts("What is two plus three?", on_reply=replies.append)
    model = ScriptedModel([call(Calculator.add, left=2, right=3), reply("Five.")])
    calculator = Calculator()
    host = cara_host(model, plugins=[calculator], host_plugins=[prompts])

    asyncio.run(run_channels(host))

    assert replies == ["Five."]
    (result,) = [m for m in model.requests[1].messages if isinstance(m, ToolMessage)]
    assert result.text == "5"


def test_agent_loads_a_skill_contributed_by_a_plugin(tmp_path):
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

    replies: list[str] = []
    prompts = ScriptedPrompts("What is the local greeting?", on_reply=replies.append)
    model = ScriptedModel(
        [
            call(SkillTools.load_skill, name="greetings"),
            call(SkillTools.read_skill_file, name="greetings", path="greeting.txt"),
            reply("Moin!"),
        ]
    )
    greetings = Greetings()
    host = cara_host(model, plugins=[greetings], host_plugins=[prompts])

    asyncio.run(run_channels(host))

    assert replies == ["Moin!"]
    loaded, resource = [
        message
        for message in model.requests[-1].messages
        if isinstance(message, ToolMessage)
    ]
    assert "Use greeting.txt for the greeting." in loaded.text
    assert resource.text == "Moin!"


@pytest.mark.parametrize("share_client", [True, False], ids=["shared", "separate"])
@pytest.mark.parametrize(
    ("tts_model", "expected_flush_on"),
    [("aura-2-viktoria-de", "chunk"), ("flux-janine-de", "end")],
    ids=["aura", "flux"],
)
def test_voice_plugins_stream_only_spoken_text_and_close_devices(
    monkeypatch, tmp_path, share_client, tts_model, expected_flush_on
):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DEEPGRAM_API_KEY", raising=False)
    (tmp_path / ".env").write_text("DEEPGRAM_API_KEY=offline-test\n", encoding="utf-8")
    devices = FakeAudioDevices()
    activation = ManualActivationSource()
    tool_activity = []
    lifecycle = []
    phrases = []

    class Capture:
        def listen(self, audio: AsyncIterator[bytes]) -> Stream[events.Event]:
            turns = self._turns(audio)
            return Stream(turns)

        async def _turns(
            self, audio: AsyncIterator[bytes]
        ) -> AsyncGenerator[events.Event]:
            async for frame in audio:
                assert frame == CHUNK
                fields: dict[str, Any] = {
                    "request_id": "test",
                    "turn_index": 0,
                    "end_of_turn_confidence": 0.9,
                }
                try:
                    yield deepgram_events.TurnUpdate(transcript="partial", **fields)
                    yield deepgram_events.TurnEagerEnd(transcript="tentative", **fields)
                    yield deepgram_events.TurnEnd(
                        transcript="What is two plus three?", **fields
                    )
                finally:
                    lifecycle.append("recognition stream closed")
                return

    class Speaker(Connectable):
        async def connect(self):
            lifecycle.append("synthesis connected")

        def stream(self, text: AsyncIterator[str]) -> SpeechStream:
            chunks = self._synthesize(text)
            audio_format = AudioFormat(Encoding.PCM_S16LE, 24_000)
            return SpeechStream(chunks, audio_format)

        async def _synthesize(self, text: AsyncIterator[str]) -> AsyncGenerator[bytes]:
            try:
                async for phrase in text:
                    phrases.append(phrase)
                    yield CHUNK
            finally:
                lifecycle.append("synthesis stream closed")

    class DeepgramClient:
        def __init__(self, *, api_key: str) -> None:
            assert api_key == "offline-test"

        async def __aenter__(self):
            lifecycle.append("client opened")
            return self

        async def __aexit__(self, *_):
            lifecycle.append("client closed")

        def streaming_stt(
            self, *, model, sample_rate, language_hints, keyterms, **turn_detection
        ):
            assert turn_detection == {
                "eot_threshold": None,
                "eager_eot_threshold": None,
            }
            assert (model, sample_rate, language_hints) == (
                "flux-general-multi",
                16_000,
                ["de", "en"],
            )
            assert keyterms == ["Sonos", "Bully Deluxe"]
            return Capture()

        def tts(self, *, model, sample_rate, flush_on):
            assert (model, sample_rate, flush_on) == (
                tts_model,
                24_000,
                expected_flush_on,
            )
            return Speaker()

    class Button(Plugin):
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

        @hook(  # pyright: ignore[reportCallIssue] -- harnessed types a shared hook with one event type
            AssistantToolStarted,
            AssistantToolCompleted,  # pyright: ignore[reportArgumentType] -- see above
        )
        def _record(self, event):
            tool_activity.append((type(event), event.name))

        @hook(AssistantSpeechCompleted)
        def _finish(self, event):
            activation.end()

    monkeypatch.setattr(deepgram_plugin, "Client", DeepgramClient)
    model = ScriptedModel(
        [call(Calculator.add, left=2, right=3), reply("Five.", reasoning="private")]
    )
    button = Button()
    calculator = Calculator()
    audio_devices = devices.plugin()
    buffered_audio = BufferedAudio()
    speech_to_text = SpeechToText()
    text_to_speech = TextToSpeech()
    if share_client:
        deepgram = Deepgram(
            stt_model="flux-general-multi",
            tts_model=tts_model,
            language_hints=["de", "en"],
            keyterms=["Sonos", "Bully Deluxe"],
        )
        speech_providers = [deepgram]
    else:
        deepgram_stt = Deepgram(
            stt_model="flux-general-multi",
            language_hints=["de", "en"],
            keyterms=["Sonos", "Bully Deluxe"],
        )
        deepgram_tts = Deepgram(tts_model=tts_model)
        speech_providers = [deepgram_stt, deepgram_tts]
    conversation = SpokenConversation(speech_start_timeout_seconds=8.0)
    turns = VoiceTurns()
    host = cara_host(
        model,
        plugins=[calculator],
        host_plugins=[
            audio_devices,
            buffered_audio,
            speech_to_text,
            text_to_speech,
            *speech_providers,
            conversation,
            turns,
            button,
        ],
    )

    async def run():
        async with asyncio.timeout(5):
            await run_channels(host)

    asyncio.run(run())

    assert phrases == ["Five."]
    assert devices.output.chunks == [CHUNK]
    assert tool_activity == [
        (AssistantToolStarted, "add"),
        (AssistantToolCompleted, "add"),
    ]
    client_count = 1 if share_client else 2
    expected_lifecycle = ["client opened"] * client_count
    expected_lifecycle += [
        "synthesis connected",
        # Every turn warms the connection up while the user speaks.
        "synthesis connected",
        "recognition stream closed",
        "synthesis stream closed",
        "synthesis connected",
    ]
    expected_lifecycle += ["client closed"] * client_count
    assert lifecycle == expected_lifecycle
    assert devices.input.stop_calls == devices.output.stop_calls == 1

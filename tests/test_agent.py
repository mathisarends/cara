import asyncio
from collections.abc import AsyncGenerator, AsyncIterable
from dataclasses import dataclass, field
from functools import partial
from typing import Any

import pytest
from doubles import (
    CHUNK,
    Calculator,
    FakeAudioDevices,
    ManualActivationSource,
    ScriptedPrompts,
    StreamingAudioInput,
    cara_host,
)
from harnessed import Plugin, Skill, SkillSource, SkillTools, hook
from harnessed.models import ToolMessage
from harnessed.testing import ScriptedModel, call, reply
from vocalbin import (
    AudioFormat,
    Encoding,
    LiveAudio,
    Speech,
    Transcriber,
    Transcription,
    Voice,
    events,
)
from vocalbin.deepgram import TurnDetection, events as deepgram_events

from cara import run_channels
from cara.audio import BufferedAudio
from cara.extensions.deepgram import Deepgram, plugin as deepgram_plugin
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


@pytest.mark.parametrize("share_plugin", [True, False], ids=["shared", "separate"])
def test_voice_plugins_stream_only_spoken_text_and_close_devices(
    monkeypatch, tmp_path, share_plugin
):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DEEPGRAM_API_KEY", raising=False)
    (tmp_path / ".env").write_text("DEEPGRAM_API_KEY=offline-test\n", encoding="utf-8")
    devices = FakeAudioDevices()
    provider_calls = _ProviderCalls()
    tool_activity: list[tuple[type, str]] = []
    monkeypatch.setattr(
        deepgram_plugin, "Transcriber", partial(_Capture, provider_calls)
    )
    monkeypatch.setattr(deepgram_plugin, "Voice", partial(_Speaker, provider_calls))
    model = ScriptedModel(
        [call(Calculator.add, left=2, right=3), reply("Five.", reasoning="private")]
    )
    button = _Button(devices.input, tool_activity)
    calculator = Calculator()
    audio_devices = devices.plugin()
    buffered_audio = BufferedAudio()
    speech_to_text = SpeechToText()
    text_to_speech = TextToSpeech()
    if share_plugin:
        deepgram = Deepgram(
            stt_model="flux-general-multi",
            tts_model="aura-2-viktoria-de",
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
        deepgram_tts = Deepgram(tts_model="aura-2-viktoria-de")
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

    assert provider_calls.phrases == ["Five."]
    assert devices.output.chunks == [CHUNK]
    assert tool_activity == [
        (AssistantToolStarted, "add"),
        (AssistantToolCompleted, "add"),
    ]
    warmed_up_while_user_speaks = "synthesis connected"
    assert provider_calls.lifecycle == [
        "synthesis connected",
        warmed_up_while_user_speaks,
        "recognition stream closed",
        "synthesis stream closed",
        "synthesis connected",
        "synthesis closed",
        "recognition closed",
    ]
    assert devices.input.stop_calls == devices.output.stop_calls == 1


@dataclass(slots=True)
class _ProviderCalls:
    lifecycle: list[str] = field(default_factory=list)
    phrases: list[str] = field(default_factory=list)


class _Capture(Transcriber[LiveAudio]):
    def __init__(
        self,
        provider_calls: _ProviderCalls,
        *,
        api_key,
        model,
        language,
        turn_detection,
    ):
        self._provider_calls = provider_calls
        assert api_key == "offline-test"
        assert (model, language) == ("flux-general-multi", ("de", "en"))
        assert turn_detection == TurnDetection()

    def with_options(self, *, keyterms):
        assert keyterms == ("Sonos", "Bully Deluxe")
        return self

    async def aclose(self):
        self._provider_calls.lifecycle.append("recognition closed")

    def listen(self, audio: LiveAudio) -> Transcription:
        assert audio.format == AudioFormat(Encoding.PCM_S16LE, 16_000)
        turns = self._turns(audio)
        return Transcription(turns)

    async def _turns(self, audio: LiveAudio) -> AsyncGenerator[events.Event]:
        async for frame in audio.chunks:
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
                self._provider_calls.lifecycle.append("recognition stream closed")
            return


class _Speaker(Voice):
    def __init__(self, provider_calls: _ProviderCalls, voice, *, api_key):
        self._provider_calls = provider_calls
        assert (voice, api_key) == ("aura-2-viktoria-de", "offline-test")

    def with_options(self, **options):
        assert options == {"format": AudioFormat(Encoding.PCM_S16LE, 24_000)}
        return self

    async def aclose(self):
        self._provider_calls.lifecycle.append("synthesis closed")

    async def warm_up(self):
        self._provider_calls.lifecycle.append("synthesis connected")

    def speak(self, text: str | AsyncIterable[str]) -> Speech:
        assert not isinstance(text, str)
        chunks = self._synthesize(text)
        audio_format = AudioFormat(Encoding.PCM_S16LE, 24_000)
        return Speech(chunks, audio_format)

    async def _synthesize(self, text: AsyncIterable[str]) -> AsyncGenerator[bytes]:
        try:
            async for phrase in text:
                self._provider_calls.phrases.append(phrase)
                yield CHUNK
        finally:
            self._provider_calls.lifecycle.append("synthesis stream closed")


class _Button(Plugin):
    def __init__(
        self, microphone: StreamingAudioInput, tool_activity: list[tuple[type, str]]
    ) -> None:
        super().__init__()
        self._microphone = microphone
        self._tool_activity = tool_activity
        self._activation = ManualActivationSource()

    @hook(CollectVoiceInputs)
    def _register(self, event):
        event.activations.append(self._activation)

    @hook(SessionStarted)
    def _press(self, event):
        self._activation.activate(ListenActivation())

    @hook(UserTurnStarted)
    def _speak(self, event):
        if not self._tool_activity:
            self._microphone.emit(CHUNK)

    @hook(  # pyright: ignore[reportCallIssue] -- harnessed types a shared hook with one event type
        AssistantToolStarted,
        AssistantToolCompleted,  # pyright: ignore[reportArgumentType] -- see above
    )
    def _record(self, event):
        self._tool_activity.append((type(event), event.name))

    @hook(AssistantSpeechCompleted)
    def _finish(self, event):
        self._activation.end()

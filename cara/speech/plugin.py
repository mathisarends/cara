import asyncio
import logging
from collections.abc import AsyncGenerator, AsyncIterator
from typing import override

from harnessed import Plugin, PluginScope, needs
from vocalbin import AudioFormat as VoiceFormat, Encoding, LiveAudio, Voice, events

from cara.audio import AudioFormat, BufferedAudioInput

from .phrases import starting_with
from .ports import (
    INCREMENTAL_TTS_FACTORY,
    SPEECH_RECOGNITION,
    SPEECH_SYNTHESIS,
    STREAMING_STT_FACTORY,
    FinalTranscript,
    LikelyTranscript,
    RecognitionEvent,
    SpeechDetected,
    SpeechResumed,
)
from .voice_effect import MetallicVoice, VoiceEffect

logger = logging.getLogger(__name__)


class SpeechToText(Plugin, provides=SPEECH_RECOGNITION):
    _audio_input = needs(BufferedAudioInput)
    _streaming_stt_factory = needs(STREAMING_STT_FACTORY)

    @override
    async def setup(self, scope: PluginScope) -> None:
        audio_format = self._audio_input.format
        if audio_format.channels != 1 or audio_format.sample_width != 2:
            raise ValueError("Speech-to-text requires mono PCM16 input")
        self._sample_rate = audio_format.sample_rate

    async def recognize(
        self,
        audio: AsyncIterator[bytes],
        *,
        previous_reply: str | None = None,  # noqa: ARG002 -- part of the recognition port
        keyterms: tuple[str, ...] = (),
    ) -> AsyncGenerator[RecognitionEvent]:
        transcriber = self._streaming_stt_factory(keyterms)
        live_audio = LiveAudio(audio, sample_rate=self._sample_rate)
        async with transcriber.listen(live_audio) as turns:
            async for event in turns:
                match event:
                    case events.TurnEnd(transcript=transcript):
                        yield FinalTranscript(transcript.strip())
                        return
                    case events.TurnEagerEnd(transcript=transcript) if (
                        transcript.strip()
                    ):
                        yield LikelyTranscript(transcript.strip())
                    case events.TurnResume():
                        yield SpeechResumed()
                    case events.TurnStart():
                        yield SpeechDetected()
                    case events.TurnUpdate(transcript=transcript) if transcript.strip():
                        yield SpeechDetected()


class TextToSpeech(Plugin, provides=SPEECH_SYNTHESIS):
    _incremental_tts_factory = needs(INCREMENTAL_TTS_FACTORY)

    def __init__(
        self,
        sample_rate: int = 24_000,
        *,
        voice_effect: VoiceEffect | None = None,
    ) -> None:
        super().__init__()
        self._output_format = AudioFormat(sample_rate=sample_rate)
        self._voice_effect = voice_effect

    @property
    def output_format(self) -> AudioFormat:
        return self._output_format

    async def setup(self, scope: PluginScope) -> None:
        self._voice = self._incremental_tts_factory(self._output_format.sample_rate)
        self._connecting: asyncio.Task[None] | None = None
        await self._voice.warm_up()
        scope.effect(self._stop_connecting)

    def warm_up(self) -> None:
        if self._connecting is not None and not self._connecting.done():
            return
        self._connecting = asyncio.create_task(_reconnect(self._voice))

    async def _stop_connecting(self) -> None:
        if self._connecting is not None:
            self._connecting.cancel()
            await asyncio.gather(self._connecting, return_exceptions=True)

    async def synthesize(self, phrases: AsyncIterator[str]) -> AsyncGenerator[bytes]:
        phrase = await anext(phrases, None)
        if phrase is None:
            return
        remaining = starting_with(phrase, phrases)
        async with self._voice.speak(remaining) as speech:
            audio_format = speech.format
            if not _is_raw_mono(audio_format, self._output_format.sample_rate):
                raise ValueError(
                    "Text-to-speech requires raw mono PCM16 output at "
                    f"{self._output_format.sample_rate} Hz"
                )
            metallic_voice: MetallicVoice | None = None
            if self._voice_effect is VoiceEffect.METALLIC:
                metallic_voice = MetallicVoice(self._output_format.sample_rate)
            async for chunk in speech:
                yield chunk if metallic_voice is None else metallic_voice.apply(chunk)


def _is_raw_mono(audio_format: VoiceFormat, sample_rate: int) -> bool:
    if audio_format.encoding != Encoding.PCM_S16LE or audio_format.container:
        return False
    return (audio_format.sample_rate, audio_format.channels) == (sample_rate, 1)


async def _reconnect(voice: Voice) -> None:
    try:
        await voice.warm_up()
    except Exception:
        logger.warning("Could not reconnect text-to-speech", exc_info=True)

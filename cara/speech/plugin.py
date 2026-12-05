import asyncio
import logging
from collections.abc import AsyncGenerator, AsyncIterator

from harnessed import Plugin, PluginScope, needs
from vocalbin import Connectable, Encoding, events

from cara.audio import AudioFormat, BufferedAudioInput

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
from .phrases import starting_with
from .prerendered import PrerenderedAudio, PrerenderedPhrase
from .voice_effect import MetallicVoice, VoiceEffect

logger = logging.getLogger(__name__)


class SpeechToText(Plugin, provides=SPEECH_RECOGNITION):
    _audio_input = needs(BufferedAudioInput)
    _streaming_stt_factory = needs(STREAMING_STT_FACTORY)

    async def setup(self, scope: PluginScope) -> None:
        audio_format = self._audio_input.format
        if audio_format.channels != 1 or audio_format.sample_width != 2:
            raise ValueError("Speech-to-text requires mono PCM16 input")
        self._streaming_stt = self._streaming_stt_factory(audio_format.sample_rate)

    async def recognize(
        self, audio: AsyncIterator[bytes]
    ) -> AsyncGenerator[RecognitionEvent]:
        async with self._streaming_stt.listen(audio) as turns:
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
        incremental_tts = self._incremental_tts_factory(self._output_format.sample_rate)
        self._connection: Connectable | None = None
        self._connecting: asyncio.Task[None] | None = None
        if isinstance(incremental_tts, Connectable):
            await incremental_tts.connect()
            self._connection = incremental_tts
            scope.effect(self._stop_connecting)
        self._incremental_tts = incremental_tts

    def warm_up(self) -> None:
        """Reopen the provider connection in the background if it has closed.

        A cancelled response and the provider's idle timeout both close it, and
        reopening it only once the answer is ready would delay the first audio.
        """
        if self._connection is None or (
            self._connecting is not None and not self._connecting.done()
        ):
            return
        self._connecting = asyncio.create_task(_reconnect(self._connection))

    async def _stop_connecting(self) -> None:
        if self._connecting is not None:
            self._connecting.cancel()
            await asyncio.gather(self._connecting, return_exceptions=True)

    async def synthesize(self, phrases: AsyncIterator[str]) -> AsyncGenerator[bytes]:
        phrase = await anext(phrases, None)
        # Rendered by this synthesizer, so they already carry its voice and effect.
        while isinstance(phrase, PrerenderedPhrase):
            prerendered_audio = PrerenderedAudio(phrase.audio)
            yield prerendered_audio
            phrase = await anext(phrases, None)
        if phrase is None:
            return
        remaining = starting_with(phrase, phrases)
        async with self._incremental_tts.stream(remaining) as speech:
            audio_format = speech.format
            if (
                audio_format.encoding != Encoding.PCM_S16LE
                or audio_format.sample_rate != self._output_format.sample_rate
                or audio_format.channels != 1
                or audio_format.container is not None
            ):
                raise ValueError(
                    "Text-to-speech requires raw mono PCM16 output at "
                    f"{self._output_format.sample_rate} Hz"
                )
            # Every stream gets its own layer, which remembers how the speech
            # went on.
            metallic_voice: MetallicVoice | None = None
            if self._voice_effect is VoiceEffect.METALLIC:
                metallic_voice = MetallicVoice(self._output_format.sample_rate)
            async for chunk in speech:
                yield chunk if metallic_voice is None else metallic_voice.apply(chunk)


async def _reconnect(connection: Connectable) -> None:
    try:
        # Returns at once while the connection is open.
        await connection.connect()
    except Exception:
        # The next response opens the connection itself and reports the failure.
        logger.warning("Could not reconnect text-to-speech", exc_info=True)

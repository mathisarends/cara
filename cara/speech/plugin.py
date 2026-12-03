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
                    case events.TurnEagerEnd(transcript=transcript) if transcript.strip():
                        yield LikelyTranscript(transcript.strip())
                    case events.TurnResume():
                        yield SpeechResumed()
                    case events.TurnStart():
                        yield SpeechDetected()
                    case events.TurnUpdate(transcript=transcript) if transcript.strip():
                        yield SpeechDetected()


class TextToSpeech(Plugin, provides=SPEECH_SYNTHESIS):
    _incremental_tts_factory = needs(INCREMENTAL_TTS_FACTORY)

    def __init__(self, sample_rate: int = 24_000) -> None:
        super().__init__()
        self._output_format = AudioFormat(sample_rate=sample_rate)

    @property
    def output_format(self) -> AudioFormat:
        return self._output_format

    async def setup(self, scope: PluginScope) -> None:
        incremental_tts = self._incremental_tts_factory(self._output_format.sample_rate)
        if isinstance(incremental_tts, Connectable):
            await incremental_tts.connect()
        self._incremental_tts = incremental_tts

    async def synthesize(self, phrases: AsyncIterator[str]) -> AsyncGenerator[bytes]:
        async with self._incremental_tts.stream(phrases) as speech:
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
            async for chunk in speech:
                yield chunk

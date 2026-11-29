from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import aclosing

from harnessed.kernel import PluginBase, Scope, needs
from vocalbin.deepgram import StreamingSpeechToText, TextToSpeech, events

from cara.audio import AudioFormat, BufferedAudioInput
from cara.backend.speech import (
    FinalTranscript,
    SpeechDetected,
    SpeechRecognition,
    SpeechSynthesis,
)


class DeepgramRecognition(PluginBase, SpeechRecognition, provides=SpeechRecognition):
    _audio_input = needs(BufferedAudioInput)

    def __init__(self, model: str) -> None:
        super().__init__()
        self._model = model

    async def setup(self, scope: Scope) -> None:
        fmt = self._audio_input.format
        if fmt.channels != 1 or fmt.sample_width != 2:
            raise ValueError("Deepgram requires mono PCM16 input")
        recognizer = StreamingSpeechToText(
            model=self._model, sample_rate=fmt.sample_rate
        )
        self._recognizer = await scope.enter(recognizer)

    async def recognize(
        self, audio: AsyncIterator[bytes]
    ) -> AsyncGenerator[SpeechDetected | FinalTranscript]:
        stream = self._recognizer.stream(audio)
        async with aclosing(stream):
            async for event in stream:
                if isinstance(event, events.TurnEnd):
                    yield FinalTranscript(event.transcript.strip())
                    return
                if isinstance(event, events.TurnStart) or (
                    isinstance(event, events.TurnUpdate) and event.transcript.strip()
                ):
                    yield SpeechDetected()


class DeepgramSynthesis(PluginBase, SpeechSynthesis, provides=SpeechSynthesis):
    def __init__(self, model: str, sample_rate: int = 24_000) -> None:
        super().__init__()
        self._model = model
        self._output_format = AudioFormat(sample_rate=sample_rate)

    @property
    def output_format(self) -> AudioFormat:
        return self._output_format

    async def setup(self, scope: Scope) -> None:
        synthesizer = TextToSpeech(
            model=self._model,
            sample_rate=self.output_format.sample_rate,
            flush_on="chunk",
        )
        self._synthesizer = await scope.enter(synthesizer)
        await self._synthesizer.connect()

    async def synthesize(self, phrases: AsyncIterator[str]) -> AsyncGenerator[bytes]:
        stream = self._synthesizer.stream_incremental(phrases)
        async with aclosing(stream):
            async for chunk in stream:
                yield chunk

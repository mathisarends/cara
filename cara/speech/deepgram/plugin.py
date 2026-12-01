from collections.abc import AsyncGenerator, AsyncIterator

from harnessed import Plugin, PluginScope, needs, observes
from vocalbin import events
from vocalbin.deepgram import Client, Credentials

from cara.audio import AudioFormat, BufferedAudioInput
from cara.speech.ports import (
    SPEECH_RECOGNITION,
    SPEECH_SYNTHESIS,
    FinalTranscript,
    SpeechDetected,
)


class Deepgram(Plugin, provides=True):
    async def setup(self, scope: PluginScope) -> None:
        self._deepgram_client = await _resolve_deepgram_client(scope)

    @property
    def client(self) -> Client:
        return self._deepgram_client


async def _resolve_deepgram_client(
    scope: PluginScope, deepgram: Deepgram | None = None
) -> Client:
    if deepgram is not None:
        return deepgram.client
    credentials = Credentials(_env_file=".env")
    deepgram_client = Client(api_key=credentials.api_key.get_secret_value())
    return await scope.enter(deepgram_client)


class DeepgramRecognition(Plugin, provides=SPEECH_RECOGNITION):
    _audio_input = needs(BufferedAudioInput)
    _deepgram = observes(Deepgram)

    def __init__(self, model: str, *, language_hints: list[str] | None = None) -> None:
        super().__init__()
        self._model = model
        self._language_hints = None if language_hints is None else language_hints.copy()

    async def setup(self, scope: PluginScope) -> None:
        fmt = self._audio_input.format
        if fmt.channels != 1 or fmt.sample_width != 2:
            raise ValueError("Deepgram requires mono PCM16 input")
        deepgram_client = await _resolve_deepgram_client(scope, self._deepgram)
        self._recognizer = deepgram_client.streaming_stt(
            model=self._model,
            sample_rate=fmt.sample_rate,
            language_hints=self._language_hints,
        )

    async def recognize(
        self, audio: AsyncIterator[bytes]
    ) -> AsyncGenerator[SpeechDetected | FinalTranscript]:
        async with self._recognizer.listen(audio) as turns:
            async for event in turns:
                if isinstance(event, events.TurnEnd):
                    yield FinalTranscript(event.transcript.strip())
                    return
                if isinstance(event, events.TurnStart) or (
                    isinstance(event, events.TurnUpdate) and event.transcript.strip()
                ):
                    yield SpeechDetected()


class DeepgramSynthesis(Plugin, provides=SPEECH_SYNTHESIS):
    _deepgram = observes(Deepgram)

    def __init__(self, model: str, sample_rate: int = 24_000) -> None:
        super().__init__()
        self._model = model
        self._output_format = AudioFormat(sample_rate=sample_rate)

    @property
    def output_format(self) -> AudioFormat:
        return self._output_format

    async def setup(self, scope: PluginScope) -> None:
        deepgram_client = await _resolve_deepgram_client(scope, self._deepgram)
        synthesizer = deepgram_client.tts(
            model=self._model,
            sample_rate=self.output_format.sample_rate,
            flush_on="chunk",
        )
        await synthesizer.connect()
        self._synthesizer = synthesizer

    async def synthesize(self, phrases: AsyncIterator[str]) -> AsyncGenerator[bytes]:
        async with self._synthesizer.stream(phrases) as speech:
            async for chunk in speech:
                yield chunk

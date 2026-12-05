import asyncio
from collections.abc import AsyncGenerator, AsyncIterable, Callable

import pytest
from harnessed import Plugin, PluginScope
from harnessed.kernel import Scope
from vocalbin import AudioFormat, Encoding, SpeechStream

from cara.speech import (
    INCREMENTAL_TTS_FACTORY,
    SPEECH_SYNTHESIS,
    PrerenderedPhrase,
    TextToSpeech,
)


class _EchoSpeech:
    """Speaks each chunk of text as its UTF-8 bytes and notes the text it got."""

    def __init__(self) -> None:
        self.texts: list[str] = []

    def stream(self, text: AsyncIterable[str]) -> SpeechStream:
        audio_format = AudioFormat(Encoding.PCM_S16LE, sample_rate=24_000)
        return SpeechStream(self._speak(text), audio_format)

    async def _speak(self, text: AsyncIterable[str]) -> AsyncGenerator[bytes]:
        async for chunk in text:
            self.texts.append(chunk)
            yield chunk.encode()


class _SpeechProvider(Plugin):
    def __init__(self, factory: Callable[[int], _EchoSpeech]) -> None:
        super().__init__()
        self._factory = factory

    async def setup(self, scope: PluginScope) -> None:
        scope.provide(INCREMENTAL_TTS_FACTORY, self._factory)


@pytest.mark.parametrize(
    ("phrases", "audio", "synthesized"),
    [
        (
            [PrerenderedPhrase("Let me check. ", b"recorded"), "Dry ", "today."],
            [b"recorded", b"Dry ", b"today."],
            ["Dry ", "today."],
        ),
        # Nothing is left to synthesize, so no synthesis starts.
        ([PrerenderedPhrase("Got it.", b"recorded")], [b"recorded"], []),
    ],
)
def test_a_prerendered_phrase_plays_its_recording_ahead_of_synthesis(
    phrases: list[str], audio: list[bytes], synthesized: list[str]
) -> None:
    echo_speech = _EchoSpeech()

    async def spoken() -> list[bytes]:
        async def text() -> AsyncGenerator[str]:
            for phrase in phrases:
                yield phrase

        plugins = [_SpeechProvider(lambda _: echo_speech), TextToSpeech()]
        async with asyncio.timeout(5), Scope() as scope:
            await scope.install(plugins, strict=True)
            synthesizer = scope.get(SPEECH_SYNTHESIS)
            return [chunk async for chunk in synthesizer.synthesize(text())]

    assert asyncio.run(spoken()) == audio
    assert echo_speech.texts == synthesized

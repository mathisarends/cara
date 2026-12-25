from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import aclosing
from pathlib import Path

from harnessed import Plugin, PluginScope, needs
from vosk import KaldiRecognizer, Model, SetLogLevel

from cara.audio import AudioFormat, BufferedAudioInput
from cara.speech import (
    FinalTranscript,
    RecognitionEvent,
    SileroVoiceActivityDetector,
    SpeechDetected,
    SpeechRecognition,
)
from cara.voice import COMMAND_RECOGNITION, CommandCatalog

logger = logging.getLogger(__name__)

_RATE = 16_000
_BYTES_PER_SECOND = 2 * _RATE
_SILENCE_SECONDS = 0.448
_SHORT_SPEECH_SECONDS = 0.64
_MAX_COMMAND_SECONDS = 3.2
_MIN_CONFIDENCE = 0.90
_COMMON_NON_COMMANDS = (
    "[unk]",
    "ja",
    "nein",
    "nein danke",
    "danke",
    "abbrechen",
    "nicht",
    "doch nicht",
    "kein",
    "keine",
    "und",
    "aber",
    "oder",
    "wenn",
    "warum",
    "wie",
    "was",
    "ist",
    "ich",
    "du",
    "in",
    "morgen",
    "später",
    "minuten",
    "bitte nicht",
)


class LocalCommands(Plugin, provides=COMMAND_RECOGNITION):
    _audio_input = needs(BufferedAudioInput)

    def __init__(self, model_path: Path) -> None:
        super().__init__()
        self._model_path = model_path

    async def setup(self, scope: PluginScope) -> None:
        if self._audio_input.format != AudioFormat():
            raise ValueError("Local voice commands require 16 kHz mono PCM16")
        if not self._model_path.is_dir():
            raise ValueError(f"Missing Vosk model directory: {self._model_path}")
        SetLogLevel(-1)
        self._model = await asyncio.to_thread(Model, str(self._model_path))
        scope.provide(COMMAND_RECOGNITION, self._for_turn)

    def _for_turn(
        self, commands: CommandCatalog, fallback: SpeechRecognition
    ) -> SpeechRecognition:
        return _LocalTurn(self._model, commands, fallback)


class _LocalTurn:
    def __init__(
        self, model: Model, commands: CommandCatalog, fallback: SpeechRecognition
    ) -> None:
        self._model = model
        self._commands = commands
        self._fallback = fallback

    async def recognize(
        self,
        audio: AsyncIterator[bytes],
        *,
        previous_reply: str | None = None,
        keyterms: tuple[str, ...] = (),
    ) -> AsyncGenerator[RecognitionEvent]:
        prefix: list[bytes] = []
        async with aclosing(self._recognize_command(audio, prefix)) as events:
            async for event in events:
                yield event
                if isinstance(event, FinalTranscript):
                    return
        if not prefix:
            return
        replay = _replay(prefix, audio)
        stream = self._fallback.recognize(
            replay, previous_reply=previous_reply, keyterms=keyterms
        )
        async with aclosing(replay), aclosing(stream):
            async for event in stream:
                yield event

    async def _recognize_command(
        self, audio: AsyncIterator[bytes], prefix: list[bytes]
    ) -> AsyncGenerator[RecognitionEvent]:
        speech = _SpeechWindow()
        decoder = None
        async for frame in audio:
            prefix.append(frame)
            started = speech.started
            speech.feed(frame)
            if not speech.started:
                continue
            if not started:
                yield SpeechDetected()
            if speech.too_long:
                return
            may_grow_longer = speech.short and not speech.finished
            if may_grow_longer:
                continue
            try:
                decoder = await self._feed(decoder, speech, frame)
                if not speech.finished:
                    continue
                text = await asyncio.to_thread(decoder.finish, speech)
            except Exception:
                logger.exception("Local decoding failed, using general recognition")
                return
            if text is not None:
                logger.info("Recognized a local voice command")
                yield FinalTranscript(text)
            return

    async def _feed(
        self, decoder: _Decoder | None, speech: _SpeechWindow, frame: bytes
    ) -> _Decoder:
        if decoder is None:
            decoder = await asyncio.to_thread(
                _Decoder, self._model, self._commands, short=speech.short
            )
            await asyncio.to_thread(decoder.feed, speech.pcm)
        else:
            await asyncio.to_thread(decoder.feed, frame)
        return decoder


class _Decoder:
    def __init__(self, model: Model, commands: CommandCatalog, *, short: bool) -> None:
        self._phrases = _known_spellings(model, commands, short=short)
        vocabulary = list(self._phrases)
        vocabulary.extend(
            phrase
            for phrase in _COMMON_NON_COMMANDS
            if all(model.vosk_model_find_word(word) >= 0 for word in phrase.split())
        )
        grammar = json.dumps(vocabulary, ensure_ascii=False)
        self._decoder = KaldiRecognizer(model, _RATE, grammar)
        self._decoder.SetWords(True)  # noqa: FBT003 -- vosk takes no keyword

    def feed(self, chunk: bytes) -> None:
        self._decoder.AcceptWaveform(chunk)

    def finish(self, speech: _SpeechWindow) -> str | None:
        result = json.loads(self._decoder.FinalResult())
        words = result.get("result", [])
        text = self._phrases.get(result["text"])
        if not words or text is None:
            return None
        if any(word["conf"] < _MIN_CONFIDENCE for word in words):
            return None
        if not speech.fully_covered_by(words[0]["start"], words[-1]["end"]):
            return None
        return text


def _known_spellings(
    model: Model, commands: CommandCatalog, *, short: bool
) -> dict[str, str | None]:
    phrases: dict[str, str | None] = {}
    for phrase in commands.phrases:
        words = []
        for word in phrase.split():
            spelling = _unambiguous_spelling(model, word)
            if spelling is None:
                break
            words.append(spelling)
        else:
            key = " ".join(words)
            if short and len(key.split()) > 2:
                continue
            phrases[key] = None if key in phrases else phrase
    return phrases


def _unambiguous_spelling(model: Model, word: str) -> str | None:
    if model.vosk_model_find_word(word) >= 0:
        return word
    split = None
    for i in range(4, len(word) - 3):
        if (
            model.vosk_model_find_word(word[:i]) < 0
            or model.vosk_model_find_word(word[i:]) < 0
        ):
            continue
        if split is not None:
            return None
        split = f"{word[:i]} {word[i:]}"
    return split


class _SpeechWindow:
    def __init__(self) -> None:
        self._detector = SileroVoiceActivityDetector()
        self._audio = bytearray()
        self._position = 0
        self._consecutive = 0
        self._start: int | None = None
        self._end = 0

    def feed(self, frame: bytes) -> None:
        self._audio.extend(frame)
        width = self._detector.window_samples * 2
        while self._position + width <= len(self._audio):
            window = bytes(self._audio[self._position : self._position + width])
            self._position += width
            if self._detector.speech_probability(window) < 0.5:
                self._consecutive = 0
                continue
            self._consecutive += 1
            if self._start is None and self._consecutive >= 3:
                self._start = self._position - self._consecutive * width
            self._end = self._position

    @property
    def started(self) -> bool:
        return self._start is not None

    @property
    def short(self) -> bool:
        return (
            self._start is not None
            and self._end - self._start < _SHORT_SPEECH_SECONDS * _BYTES_PER_SECOND
        )

    @property
    def too_long(self) -> bool:
        return (
            self._start is not None
            and self._position - self._start > _MAX_COMMAND_SECONDS * _BYTES_PER_SECOND
        )

    @property
    def finished(self) -> bool:
        return (
            self.started
            and self._position - self._end >= _SILENCE_SECONDS * _BYTES_PER_SECOND
        )

    @property
    def pcm(self) -> bytes:
        return bytes(self._audio[self._offset :])

    def fully_covered_by(self, start: float, end: float) -> bool:
        if self._start is None:
            return False
        return (
            start <= (self._start - self._offset) / _BYTES_PER_SECOND + 0.25
            and end >= (self._end - self._offset) / _BYTES_PER_SECOND - 0.25
        )

    @property
    def _offset(self) -> int:
        return max(0, (self._start or 0) - int(0.24 * _BYTES_PER_SECOND))


async def _replay(
    prefix: list[bytes], remaining: AsyncIterator[bytes]
) -> AsyncGenerator[bytes]:
    for frame in prefix:
        yield frame
    async for frame in remaining:
        yield frame

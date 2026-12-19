import math
from collections.abc import AsyncGenerator, AsyncIterator
from uuid import UUID

from cara.audio import AudioFormat
from cara.voice.hooks import SpokenReply

# Roughly how fast synthesized speech reads text out. While synthesis is still
# behind, the pace measured so far overstates the real one, so this caps it.
_FASTEST_NATURAL_CHARACTERS_PER_SECOND = 15.0


class SpeechTimeline:
    """Lines up the text of one response with the synthesized audio it became.

    Synthesis streams audio without saying which text it belongs to. A response
    is read out at a steady pace, though, so the share of its audio that played
    gives the share of its text the user heard.
    """

    def __init__(self, audio_format: AudioFormat) -> None:
        self._bytes_per_second = (
            audio_format.sample_rate * audio_format.channels * audio_format.sample_width
        )
        self._spoken: list[str] = []
        # Compared by identity: an acknowledgement may be spoken ahead of it.
        self._first_answer_phrase: str | None = None
        self._audio_bytes = 0
        self._synthesized = False
        self._played_seconds: float | None = None

    async def answer(self, phrases: AsyncIterator[str]) -> AsyncGenerator[str]:
        """Pass the answer's phrases on, marking where the answer begins."""
        async for phrase in phrases:
            if self._first_answer_phrase is None:
                self._first_answer_phrase = phrase
            yield phrase

    async def spoken(self, phrases: AsyncIterator[str]) -> AsyncGenerator[str]:
        """Pass on the phrases as synthesis takes them, in the order they are read."""
        async for phrase in phrases:
            self._spoken.append(phrase)
            yield phrase

    def add_audio(self, pcm: bytes) -> None:
        self._audio_bytes += len(pcm)

    def finish_synthesis(self) -> None:
        """Every phrase taken so far has become audio."""
        self._synthesized = True

    def interrupt(self, played_seconds: float) -> None:
        """Note that playback stopped after ``played_seconds`` of the audio."""
        self._played_seconds = played_seconds

    def heard_text(self) -> str | None:
        """Everything spoken that played before the interruption; None without one."""
        if self._played_seconds is None:
            return None
        text = "".join(self._spoken)
        heard_length = self._heard_length(text, self._played_seconds)
        return text[:heard_length]

    def reply(self, turn_id: UUID) -> SpokenReply:
        """The answer and how much of it was heard, leaving out an acknowledgement."""
        text = "".join(self._spoken)
        played_seconds = self._played_seconds
        if played_seconds is None:
            played_seconds = 0.0
        heard_length = self._heard_length(text, played_seconds)
        answer_start = self._answer_start()
        heard = text[answer_start:heard_length] if heard_length > answer_start else ""
        return SpokenReply(turn_id, text[answer_start:], heard)

    def _heard_length(self, text: str, played_seconds: float) -> int:
        audio_seconds = self._audio_bytes / self._bytes_per_second
        if not text or audio_seconds <= 0 or played_seconds <= 0:
            return 0
        if self._synthesized and played_seconds >= audio_seconds:
            return len(text)
        pace = len(text) / audio_seconds
        if not self._synthesized:
            pace = min(pace, _FASTEST_NATURAL_CHARACTERS_PER_SECOND)
        length = min(len(text), math.floor(played_seconds * pace))
        return _word_boundary(text, length)

    def _answer_start(self) -> int:
        start = 0
        for phrase in self._spoken:
            if phrase is self._first_answer_phrase:
                return start
            start += len(phrase)
        # The answer has not reached synthesis; all that was spoken led up to it.
        return start


def _word_boundary(text: str, length: int) -> int:
    """Cut ``text[:length]`` back so it never ends inside a word."""
    if length >= len(text) or text[length].isspace():
        return length
    while length > 0 and not text[length - 1].isspace():
        length -= 1
    return length

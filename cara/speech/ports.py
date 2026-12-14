from collections.abc import AsyncGenerator, AsyncIterator, Callable
from dataclasses import dataclass
from typing import Protocol

from harnessed.kernel import Key
from vocalbin import IncrementalTextToSpeech, StreamingSpeechToText

from cara.audio import AudioFormat


@dataclass(frozen=True, slots=True)
class SpeechDetected:
    pass


@dataclass(frozen=True, slots=True)
class LikelyTranscript:
    """The user probably finished speaking; a ``SpeechResumed`` may still follow."""

    text: str


@dataclass(frozen=True, slots=True)
class SpeechResumed:
    """The user went on speaking after a ``LikelyTranscript``."""


@dataclass(frozen=True, slots=True)
class FinalTranscript:
    text: str


type RecognitionEvent = (
    SpeechDetected | LikelyTranscript | SpeechResumed | FinalTranscript
)


@dataclass(frozen=True, slots=True)
class SpeakerMatch:
    name: str | None = None
    similarity: float | None = None


class SpeakerRecognizer(Protocol):
    def identify(self, pcm: bytes) -> SpeakerMatch: ...


class SpeechRecognition(Protocol):
    def recognize(
        self,
        audio: AsyncIterator[bytes],
        *,
        previous_reply: str | None = None,
        keyterms: tuple[str, ...] = (),
    ) -> AsyncGenerator[RecognitionEvent]:
        """Follow one turn of the user's speech.

        ``previous_reply`` is what Cara said just before, which the user is
        likely answering.
        ``keyterms`` are device names and phrases specific to this turn.
        """
        ...


class SpeechSynthesis(Protocol):
    @property
    def output_format(self) -> AudioFormat: ...

    def warm_up(self) -> None:
        """Get ready to synthesize soon, without waiting for it."""
        ...

    def synthesize(self, phrases: AsyncIterator[str]) -> AsyncGenerator[bytes]:
        """Speak the phrases as raw PCM in ``output_format``."""
        ...


SPEECH_RECOGNITION = Key[SpeechRecognition]("cara.speech.recognition")
SPEAKER_RECOGNITION = Key[SpeakerRecognizer]("cara.speech.speaker_recognition")
SPEECH_SYNTHESIS = Key[SpeechSynthesis]("cara.speech.synthesis")
STREAMING_STT_FACTORY = Key[Callable[[int, tuple[str, ...]], StreamingSpeechToText]](
    "cara.speech.streaming_stt_factory"
)
INCREMENTAL_TTS_FACTORY = Key[Callable[[int], IncrementalTextToSpeech]](
    "cara.speech.incremental_tts_factory"
)

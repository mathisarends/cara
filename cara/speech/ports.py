from collections.abc import AsyncGenerator, AsyncIterator
from dataclasses import dataclass
from typing import Protocol

from harnessed.kernel import Key

from cara.audio.models import AudioFormat


@dataclass(frozen=True, slots=True)
class SpeechDetected:
    pass


@dataclass(frozen=True, slots=True)
class FinalTranscript:
    text: str


@dataclass(frozen=True, slots=True)
class SpeakerMatch:
    name: str | None = None
    similarity: float | None = None


class SpeakerRecognizer(Protocol):
    def identify(self, pcm: bytes) -> SpeakerMatch: ...


class SpeechRecognition(Protocol):
    def recognize(
        self, audio: AsyncIterator[bytes]
    ) -> AsyncGenerator[SpeechDetected | FinalTranscript]: ...


class SpeechSynthesis(Protocol):
    @property
    def output_format(self) -> AudioFormat: ...

    def synthesize(self, phrases: AsyncIterator[str]) -> AsyncGenerator[bytes]: ...


SPEECH_RECOGNITION = Key[SpeechRecognition]("cara.speech.recognition")
SPEAKER_RECOGNITION = Key[SpeakerRecognizer]("cara.speech.speaker_recognition")
SPEECH_SYNTHESIS = Key[SpeechSynthesis]("cara.speech.synthesis")

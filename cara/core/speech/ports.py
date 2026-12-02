from collections.abc import AsyncGenerator, AsyncIterator, Callable
from dataclasses import dataclass
from typing import Protocol

from harnessed.kernel import Key
from vocalbin import IncrementalTextToSpeech, StreamingSpeechToText

from cara.core.audio.models import AudioFormat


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


SPEECH_RECOGNITION = Key[SpeechRecognition]("cara.core.speech.recognition")
SPEAKER_RECOGNITION = Key[SpeakerRecognizer]("cara.core.speech.speaker_recognition")
SPEECH_SYNTHESIS = Key[SpeechSynthesis]("cara.core.speech.synthesis")
STREAMING_STT_FACTORY = Key[Callable[[int], StreamingSpeechToText]](
    "cara.core.speech.streaming_stt_factory"
)
INCREMENTAL_TTS_FACTORY = Key[Callable[[int], IncrementalTextToSpeech]](
    "cara.core.speech.incremental_tts_factory"
)

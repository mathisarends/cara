from abc import ABC, abstractmethod
from collections.abc import AsyncGenerator, AsyncIterator
from dataclasses import dataclass

from cara.audio.models import AudioFormat


@dataclass(frozen=True, slots=True)
class SpeechDetected:
    pass


@dataclass(frozen=True, slots=True)
class FinalTranscript:
    text: str


class SpeechRecognition(ABC):
    @abstractmethod
    def recognize(
        self, audio: AsyncIterator[bytes]
    ) -> AsyncGenerator[SpeechDetected | FinalTranscript]: ...


class SpeechSynthesis(ABC):
    @property
    @abstractmethod
    def output_format(self) -> AudioFormat: ...

    @abstractmethod
    def synthesize(self, phrases: AsyncIterator[str]) -> AsyncGenerator[bytes]: ...

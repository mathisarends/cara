from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Callable
from enum import Enum, auto

from .models import AudioFormat, AudioFrame
from .settings import AudioOutputSettings


class AudioPlayback(ABC):
    @abstractmethod
    async def play(self, audio: bytes) -> None: ...


class EchoPresence(ABC):
    """Reports how much of the captured audio is the assistant's own playback."""

    @property
    @abstractmethod
    def echo_confidence(self) -> float:
        """The playback's share of the recent microphone audio, in 0..1."""

    def cancels_echo_from(self, _output: AudioOutputSettings, /) -> bool:
        return True


class AudioFrameSource(ABC):
    """Sequenced frames from a shared microphone capture."""

    @property
    @abstractmethod
    def format(self) -> AudioFormat: ...

    @abstractmethod
    def live_frames(self) -> AsyncIterator[AudioFrame]:
        """Yield frames from the live tail until capture stops.

        A consumer that falls behind skips ahead to the live tail again, so
        callers must expect gaps in the sequence numbers.
        """


class AudioInput(ABC):
    @property
    @abstractmethod
    def sample_rate(self) -> int: ...

    @property
    @abstractmethod
    def channels(self) -> int: ...

    @property
    @abstractmethod
    def frames_per_chunk(self) -> int: ...

    @property
    @abstractmethod
    def is_active(self) -> bool: ...

    async def device_name(self) -> str | None:
        return None

    @abstractmethod
    async def start(self) -> None: ...

    @abstractmethod
    async def stop(self) -> None: ...

    @abstractmethod
    def stream_chunks(self) -> AsyncIterator[bytes]: ...


class Ducking(Enum):
    OFF = auto()
    SPEECH = auto()
    THINKING = auto()


class AudioOutput(ABC):
    @property
    def playout_started_at(self) -> float | None:
        return None

    def set_gap_listener(self, listener: Callable[[bytes], None] | None) -> None:
        pass

    async def device_name(self) -> str | None:
        return None

    async def wait_for_playout(self) -> None:
        pass

    async def set_ducking(self, level: Ducking) -> None:
        pass

    async def music_playing(self) -> bool:
        return False

    @property
    @abstractmethod
    def is_playing(self) -> bool: ...

    @abstractmethod
    async def start(self, *, sample_rate: int, channels: int) -> None: ...

    @abstractmethod
    async def stop(self) -> None: ...

    @abstractmethod
    async def play_chunk(self, chunk: bytes) -> None: ...

    async def finish_response(self) -> None:
        return None

    @abstractmethod
    async def clear_buffer(self) -> None: ...

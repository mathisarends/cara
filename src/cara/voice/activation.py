import asyncio
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from dataclasses import dataclass
from enum import StrEnum


class ActivationKind(StrEnum):
    WAKE_WORD = "wake_word"
    MANUAL = "manual"
    FOLLOW_UP = "follow_up"
    BARGE_IN = "barge_in"


@dataclass(frozen=True, slots=True)
class WakeWordDetection:
    sequence: int
    score: float
    name: str


@dataclass(frozen=True, slots=True)
class ListenActivation:
    sequence: int | None = None
    speech_start_timeout: float | None = None
    kind: ActivationKind = ActivationKind.MANUAL
    # Observers learn about the detection even when the runtime rejects the
    # activation, for example while a turn is already active.
    detection: WakeWordDetection | None = None


type Activation = ListenActivation


class ActivationSource(ABC):
    """Yields activations for as long as the source can produce them."""

    @abstractmethod
    def activations(self) -> AsyncIterator[Activation]: ...


class ExternalActivationSource(ActivationSource):
    """Activates on demand, for buttons, hotkeys and other out-of-band triggers."""

    def __init__(self) -> None:
        self._activations: asyncio.Queue[Activation] = asyncio.Queue()

    async def activate(self, *, speech_start_timeout: float | None = None) -> None:
        """Listen to the user, starting at live audio rather than at past history."""
        activation = ListenActivation(speech_start_timeout=speech_start_timeout)
        await self._activations.put(activation)

    async def activations(self) -> AsyncIterator[Activation]:
        while True:
            yield await self._activations.get()

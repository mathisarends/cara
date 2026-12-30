import asyncio
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from dataclasses import dataclass
from enum import StrEnum

from cara.agent import ProactivePrompts, PromptActivation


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
    speech_start_timeout_seconds: float | None = None
    kind: ActivationKind = ActivationKind.MANUAL
    detection: WakeWordDetection | None = None
    microphone: str | None = None
    nearest: bool = True


type Activation = ListenActivation | PromptActivation


class ActivationSource(ABC):
    """Yields activations for as long as the source can produce them."""

    @abstractmethod
    def activations(self) -> AsyncIterator[Activation]: ...


class ExternalActivationSource(ActivationSource):
    def __init__(self) -> None:
        self._activations: asyncio.Queue[Activation] = asyncio.Queue()

    async def activate(
        self, *, speech_start_timeout_seconds: float | None = None
    ) -> None:
        activation = ListenActivation(
            speech_start_timeout_seconds=speech_start_timeout_seconds
        )
        await self._activations.put(activation)

    async def activations(self) -> AsyncIterator[Activation]:
        while True:
            yield await self._activations.get()


class ProactivePromptActivations(ActivationSource):
    def __init__(self, proactive_prompts: ProactivePrompts) -> None:
        self._proactive_prompts = proactive_prompts

    async def activations(self) -> AsyncIterator[Activation]:
        async for prompt in self._proactive_prompts.prompts():
            yield prompt

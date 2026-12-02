import asyncio
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from dataclasses import dataclass
from enum import StrEnum

from cara.agent import ProactivePrompts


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
    # Observers learn about the detection even when the runtime rejects the
    # activation, for example while a turn is already active.
    detection: WakeWordDetection | None = None


@dataclass(frozen=True, slots=True)
class PromptActivation:
    """The assistant speaks first, answering ``prompt`` instead of the user.

    It waits until the voice session is free, so it never cuts off the user.
    """

    prompt: str


type Activation = ListenActivation | PromptActivation


class ActivationSource(ABC):
    """Yields activations for as long as the source can produce them."""

    @abstractmethod
    def activations(self) -> AsyncIterator[Activation]: ...


class ExternalActivationSource(ActivationSource):
    """Activates on demand, for buttons, hotkeys and other out-of-band triggers."""

    def __init__(self) -> None:
        self._activations: asyncio.Queue[Activation] = asyncio.Queue()

    async def activate(
        self, *, speech_start_timeout_seconds: float | None = None
    ) -> None:
        """Listen to the user, starting at live audio rather than at past history."""
        activation = ListenActivation(
            speech_start_timeout_seconds=speech_start_timeout_seconds
        )
        await self._activations.put(activation)

    async def activations(self) -> AsyncIterator[Activation]:
        while True:
            yield await self._activations.get()


class ProactivePromptActivations(ActivationSource):
    """Turns the prompts of turns the assistant starts itself into activations."""

    def __init__(self, proactive_prompts: ProactivePrompts) -> None:
        self._proactive_prompts = proactive_prompts

    async def activations(self) -> AsyncIterator[Activation]:
        async for prompt in self._proactive_prompts.prompts():
            yield PromptActivation(prompt)

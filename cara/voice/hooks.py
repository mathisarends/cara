from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field

from harnessed.kernel import Bail, Emit

from cara.voice.activation import ActivationSource, ListenActivation


@dataclass(frozen=True, slots=True)
class BargeInSignal:
    """Marks the captured audio position at which the user took the floor."""

    sequence: int
    microphone: str | None = None


@dataclass
class CollectVoiceInputs(Emit):
    activations: list[ActivationSource] = field(default_factory=list)
    interruptions: list[Callable[[], AsyncIterator[BargeInSignal]]] = field(
        default_factory=list
    )


@dataclass(frozen=True)
class RespondingActivation(Bail[BargeInSignal]):
    """A new activation while waiting for the agent or playing its response."""

    activation: ListenActivation

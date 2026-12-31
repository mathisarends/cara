from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field

from harnessed.kernel import Bail, Emit

from .activation import ActivationSource, ListenActivation


@dataclass(frozen=True, slots=True)
class BargeInSignal:
    sequence: int
    microphone: str | None = None


# smelt: ignore[modeling/missing-dataclass-option] -- plugins append their inputs while the event is collected.
@dataclass
class CollectVoiceInputs(Emit):
    activations: list[ActivationSource] = field(default_factory=list)
    interruptions: list[Callable[[], AsyncIterator[BargeInSignal]]] = field(
        default_factory=list
    )


@dataclass(frozen=True)
class RespondingActivation(Bail[BargeInSignal]):
    activation: ListenActivation

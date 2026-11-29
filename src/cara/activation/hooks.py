from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field

from harnessed.kernel import Bail, Emit

from cara.activation.port import Activation, ActivationSource
from cara.barge_in.port import BargeInSignal


@dataclass
class CollectVoiceInputs(Emit):
    activations: list[ActivationSource] = field(default_factory=list)
    interruptions: list[Callable[[], AsyncIterator[BargeInSignal]]] = field(
        default_factory=list
    )


@dataclass(frozen=True)
class RespondingActivation(Bail[BargeInSignal]):
    """A new activation while waiting for the agent or playing its response."""

    activation: Activation

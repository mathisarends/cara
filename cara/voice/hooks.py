from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from uuid import UUID

from harnessed.kernel import Bail, Emit, Waterfall
from harnessed.models import UserMessage

from .activation import ActivationSource, ListenActivation

_HEARD_EXCERPT_WORDS = 12


@dataclass(frozen=True, slots=True)
class BargeInSignal:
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
    activation: ListenActivation


@dataclass(frozen=True, slots=True)
class SpokenReply:
    turn_id: UUID
    text: str
    heard: str


@dataclass(frozen=True)
class InterruptionNotice(Waterfall[UserMessage | None]):
    reply: SpokenReply


async def interruption_notice(reply: SpokenReply) -> UserMessage | None:
    text = reply.text.strip()
    heard = reply.heard.strip()
    if not text:
        notice = "The user interrupted you before you had said anything aloud."
    elif not heard:
        notice = (
            "The user interrupted you before hearing any of your reply. "
            "Do not assume they know anything from it."
        )
    elif heard == text:
        notice = "The user interrupted you after hearing everything you had said."
    else:
        notice = (
            f"The user interrupted you. They heard your reply only up to "
            f'"{_tail(heard)}". '
            "They did not hear the rest, so do not assume they know it."
        )
    return UserMessage(notice)


def _tail(heard: str) -> str:
    words = heard.split()
    if len(words) <= _HEARD_EXCERPT_WORDS:
        return heard
    excerpt = " ".join(words[-_HEARD_EXCERPT_WORDS:])
    return f"…{excerpt}"

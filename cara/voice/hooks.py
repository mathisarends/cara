from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from uuid import UUID

from harnessed.kernel import Bail, Emit, Waterfall
from harnessed.models import UserMessage

from .activation import ActivationSource, ListenActivation

# How much of the heard reply the default notice quotes, so the model finds the spot.
_HEARD_EXCERPT_WORDS = 12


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


@dataclass(frozen=True, slots=True)
class SpokenReply:
    """How much of the assistant's spoken reply the user heard before they spoke.

    ``text`` is the reply as it went to speech synthesis, without a spoken
    acknowledgement, and ``heard`` the beginning of it that played, cut back to
    a word boundary. The model usually writes faster than it is read out, so
    the thread holds more than ``text``. ``heard`` is estimated from playback
    time and leans toward too little.
    """

    turn_id: UUID
    text: str
    heard: str


@dataclass(frozen=True)
class InterruptionNotice(Waterfall[UserMessage | None]):
    """What the live thread learns when the user speaks over the assistant's reply.

    The thread keeps the whole reply, so the notice tells the model what the
    user missed. It is appended before the user's next words reach the thread.
    Return None to append nothing.
    """

    reply: SpokenReply


async def interruption_notice(reply: SpokenReply) -> UserMessage | None:
    """The default notice: which part of the reply the user heard."""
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
            f'The user interrupted you. They heard your reply only up to "{_tail(heard)}". '
            "They did not hear the rest, so do not assume they know it."
        )
    return UserMessage(notice)


def _tail(heard: str) -> str:
    words = heard.split()
    if len(words) <= _HEARD_EXCERPT_WORDS:
        return heard
    excerpt = " ".join(words[-_HEARD_EXCERPT_WORDS:])
    return f"…{excerpt}"

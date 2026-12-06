from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Protocol

from harnessed.kernel import Key


@dataclass(frozen=True, slots=True)
class CommandOutcome:
    """What a carried-out command leaves behind.

    ``summary`` goes to the thread in English. ``spoken`` is the reply in the
    user's language; None says nothing, because the effect speaks for itself.
    """

    summary: str
    spoken: str | None = None


@dataclass(frozen=True, slots=True)
class RecognizedCommand:
    """A command an utterance was recognized as, ready to be carried out.

    Recognizing acts on nothing, so an utterance can be recognized before the
    user has surely finished speaking. ``run`` carries the command out and
    raises when it cannot.
    """

    name: str
    run: Callable[[], Awaitable[CommandOutcome]]


class CommandRecognition(Protocol):
    async def __call__(self, transcript: str) -> RecognizedCommand | None:
        """The command ``transcript`` means as a whole; None leaves it to the model."""
        ...


COMMAND_RECOGNITION = Key[CommandRecognition]("cara.commands.recognition")

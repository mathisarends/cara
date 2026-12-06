from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field

from pydantic import BaseModel, ConfigDict


@dataclass(frozen=True, slots=True)
class CommandResult:
    """What a command did, in words for the thread and values for a spoken reply.

    ``summary`` is an English sentence the model reads later. ``values`` are
    what a reply in the user's language is built from, such as the new volume.
    """

    summary: str
    values: Mapping[str, object] = field(default_factory=dict)


class NoArguments(BaseModel):
    """The arguments of a command that takes none."""

    model_config = ConfigDict(extra="forbid", frozen=True)


@dataclass(frozen=True, slots=True)
class Command[Arguments: BaseModel]:
    """One frequent request that Cara carries out without her model.

    A command is independent of any language: a recognizer decides which
    utterances mean it and fills ``arguments``. ``description`` tells a
    recognizer that reads no phrases what the command is for.

    The handler runs with the voice origin of the request and raises when it
    cannot carry the command out; the model then answers the request instead.
    """

    name: str
    description: str
    arguments: type[Arguments]
    handler: Callable[[Arguments], Awaitable[CommandResult]]

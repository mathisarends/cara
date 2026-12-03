from collections.abc import Iterable
from dataclasses import dataclass

from harnessed import Plugin


@dataclass(frozen=True, slots=True)
class Contribution:
    """The plugins one part of Cara adds, sorted by where they run.

    A background task researches and works in the workspace, so it gets the
    ``shared`` plugins. Plugins that act on the conversation it left, such as
    switching the model or the speaker, go in ``conversation`` and never reach
    a task.
    """

    # Process-lifetime plugins: devices, the voice channel, background jobs.
    runtime: tuple[Plugin, ...] = ()
    # Session plugins of the live conversation and of background tasks alike.
    shared: tuple[Plugin, ...] = ()
    # Session plugins of the live conversation only.
    conversation: tuple[Plugin, ...] = ()
    # Session plugins of background tasks only.
    task: tuple[Plugin, ...] = ()


@dataclass(frozen=True, slots=True)
class CaraPlugins:
    """Every contribution's plugins, merged in the order the parts were given."""

    runtime: tuple[Plugin, ...]
    conversation: tuple[Plugin, ...]
    task: tuple[Plugin, ...]

    @classmethod
    def merge(cls, contributions: Iterable[Contribution]) -> "CaraPlugins":
        runtime: list[Plugin] = []
        conversation: list[Plugin] = []
        task: list[Plugin] = []
        for contribution in contributions:
            runtime.extend(contribution.runtime)
            conversation.extend(contribution.shared)
            conversation.extend(contribution.conversation)
            task.extend(contribution.shared)
            task.extend(contribution.task)
        return cls(tuple(runtime), tuple(conversation), tuple(task))

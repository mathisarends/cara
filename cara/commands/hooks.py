from typing import Any

from harnessed.kernel import Emit

from .models import Command


class CollectCommands(Emit):
    """Ask every plugin for the commands it can carry out directly."""

    def __init__(self) -> None:
        self._commands: dict[str, Command[Any]] = {}

    @property
    def commands(self) -> tuple[Command[Any], ...]:
        return tuple(self._commands.values())

    def add(self, command: Command[Any]) -> None:
        if command.name in self._commands:
            raise ValueError(f"The command {command.name!r} is registered twice")
        self._commands[command.name] = command

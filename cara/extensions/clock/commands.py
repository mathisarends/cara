from datetime import datetime

from harnessed import Plugin, hook
from tzlocal import get_localzone

from cara.commands import CollectCommands, Command, CommandResult, NoArguments


class ClockCommands(Plugin):
    """Offer the time on this device as a direct command."""

    @hook(CollectCommands)
    def _register(self, event: CollectCommands) -> None:
        command = Command(
            "clock.time", "Tell the time on this device.", NoArguments, _local_time
        )
        event.add(command)


async def _local_time(arguments: NoArguments) -> CommandResult:
    now = datetime.now(get_localzone()).replace(microsecond=0)
    return CommandResult(f"Looked up the local time: {now:%H:%M}.", {"time": now})

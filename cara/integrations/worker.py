from typing import Protocol

from .events import EventWriter


class Worker(Protocol):
    @property
    def name(self) -> str: ...

    async def run(self, events: EventWriter) -> None:
        """Run until cancelled. An exception or a normal return triggers a restart."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from pydantic import JsonValue


@dataclass(frozen=True, slots=True)
class Event:
    id: str
    type: str
    occurred_at: datetime
    data: Mapping[str, JsonValue]


class EventWriter(Protocol):
    @property
    def cursor(self) -> str | None:
        """Last committed position, or None before this worker's first checkpoint."""

    async def append(
        self, events: Sequence[Event], *, cursor: str | None = None
    ) -> None:
        """Commit events and the checkpoint together. None preserves the cursor.

        IDs are unique per integration. Timestamps must include an offset.
        An empty batch signals a successful check.
        """

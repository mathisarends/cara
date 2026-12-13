from dataclasses import dataclass
from datetime import datetime
from typing import Protocol


class RunHistory(Protocol):
    """Where the heartbeat learns which automation runs went wrong."""

    async def describe_unsuccessful_runs(self, since: datetime) -> list[str]:
        """One line per run started since ``since`` that did not do what was asked."""
        ...


@dataclass(frozen=True, slots=True)
class Notice:
    """Something a heartbeat check found that the user has not heard yet."""

    text: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class HeartbeatStatus:
    schedule: str
    timezone: str
    last_check_at: datetime | None
    next_check_at: datetime
    # ``None`` unless the user paused the checks until a time still ahead.
    paused_until: datetime | None

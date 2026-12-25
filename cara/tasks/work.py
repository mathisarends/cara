from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from types import TracebackType
from typing import Protocol

type AskUser = Callable[[str], Awaitable[str | None]]


@dataclass(frozen=True, slots=True)
class TaskActivity:
    steps: int
    recent_tools: tuple[str, ...]
    latest_note: str | None


@dataclass(frozen=True, slots=True)
class TaskAssignment:
    session_id: str
    workspace: str | None
    ask_user: AskUser


class TaskWorker(Protocol):
    """One run of a background task.

    Cancelling ``run`` stops the work. ``steer`` adds a message to the running
    work and ``activity`` tells what it did so far.
    """

    @property
    def activity(self) -> TaskActivity: ...

    async def run(self, prompt: str) -> str:
        """Work on ``prompt`` and return the final answer."""
        ...

    async def steer(self, message: str) -> bool:
        """Add ``message`` to the running work; False once the work has ended."""
        ...


class TaskWorkers(Protocol):
    """Open a worker for each run of a background task. Enter before use."""

    async def __aenter__(self) -> TaskWorkers: ...

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None: ...

    @property
    def workspaces(self) -> tuple[str, ...]: ...

    def worker(self, assignment: TaskAssignment) -> TaskWorker: ...

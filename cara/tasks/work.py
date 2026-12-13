from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from types import TracebackType
from typing import Protocol, Self

# Ask the user a question for a task and wait; ``None`` when no answer came in
# time. The wait does not count towards the task's time limit.
type AskUser = Callable[[str], Awaitable[str | None]]


@dataclass(frozen=True, slots=True)
class TaskActivity:
    """What a background task's worker has done in its current run so far."""

    steps: int
    # The latest actions, oldest first, such as a command or a web search.
    recent_tools: tuple[str, ...]
    # The latest text the worker wrote, often what it is about to do next.
    latest_note: str | None


@dataclass(frozen=True, slots=True)
class TaskAssignment:
    """What a worker needs to know about the task it works on."""

    # Stays the same across a task's follow-ups, so a worker can continue the
    # work it did before.
    session_id: str
    # One of the workers' named workspaces, or ``None`` for work that needs none.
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

    async def __aenter__(self) -> Self: ...

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None: ...

    @property
    def workspaces(self) -> tuple[str, ...]: ...

    def worker(self, assignment: TaskAssignment) -> TaskWorker: ...

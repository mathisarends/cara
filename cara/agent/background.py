import asyncio
from collections import deque
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import timedelta

from harnessed import RunResult, Session, events
from harnessed.events.stream import TurnResultEvent
from harnessed.models import StopReason
from harnessed.runtime.handles import RunHandle, RunStream
from harnessed.sessions import SessionStore

from .runs import SessionOpener, steer_running_turn

# How many of a task's latest tool calls its progress names.
_RECENT_TOOLS = 5
# How long a task may keep working after it was told to wrap up.
_WRAP_UP_GRACE = timedelta(seconds=90)
_WRAP_UP = (
    "<deadline>Your time for this task is up. Do not start further research. "
    "Give your final answer now from what you have found so far, and say what "
    "is still open.</deadline>"
)


@dataclass(frozen=True, slots=True)
class TaskResult:
    text: str
    # False when the time or step limit cut the work short; the text then
    # holds what the task had found until then.
    finished: bool


@dataclass(frozen=True, slots=True)
class TaskActivity:
    """What a background task's worker has done in its current run so far."""

    steps: int
    # The tools of the latest calls, oldest first.
    recent_tools: tuple[str, ...]
    # The latest text the worker wrote, often what it is about to do next.
    latest_note: str | None


class BackgroundWork:
    """Open workers for tasks the live thread handed off, in sessions no thread records.

    The work runs on its own agent, so a task has the tools to research and
    none that act on the thread it left.
    """

    def __init__(self, agent: SessionOpener) -> None:
        self._agent = agent

    def worker(
        self, session_id: str | None = None, session_store: SessionStore | None = None
    ) -> "TaskWorker":
        """A worker for one run; with a store, a later worker for ``session_id`` continues it."""
        return TaskWorker(self._agent, session_id, session_store)


class TaskWorker:
    """One run of a background task on its worker session.

    Once ``time_limit`` has passed, the model is told to answer with what it
    has; if it is still working a grace period later, the work is cancelled.
    Time spent ``waiting`` for the user does not count. ``steer`` adds a
    message to the running work and ``activity`` tells what it did so far.
    """

    def __init__(
        self,
        agent: SessionOpener,
        session_id: str | None,
        session_store: SessionStore | None,
    ) -> None:
        self._agent = agent
        self._session_id = session_id
        self._session_store = session_store
        self._session: Session | None = None
        self._run: RunStream[None] | None = None
        self._queued: list[str] = []
        self._ended = False
        self._steps = 0
        self._recent_tools: deque[str] = deque(maxlen=_RECENT_TOOLS)
        self._latest_note: str | None = None
        # The text of the step the model is writing now.
        self._writing: list[str] = []
        self._wrap_up_at = 0.0
        self._deadline_at = 0.0
        self._deadline: asyncio.Timeout | None = None
        self._resumed = asyncio.Event()
        self._resumed.set()

    @property
    def activity(self) -> TaskActivity:
        writing = "".join(self._writing).strip()
        latest_note = writing or self._latest_note
        return TaskActivity(self._steps, tuple(self._recent_tools), latest_note)

    async def run(self, prompt: str, time_limit: timedelta) -> TaskResult:
        """Work on ``prompt`` and return the answer; raises ``TimeoutError`` without one."""
        loop = asyncio.get_running_loop()
        self._wrap_up_at = loop.time() + time_limit.total_seconds()
        self._deadline_at = self._wrap_up_at + _WRAP_UP_GRACE.total_seconds()
        try:
            async with (
                self._agent.session(
                    id=self._session_id, store=self._session_store
                ) as session,
                session.stream(prompt) as run,
            ):
                self._session = session
                self._run = run
                for message in self._queued:
                    await steer_running_turn(session, run, message)
                self._queued.clear()
                wrap_up = asyncio.create_task(self._wrap_up(session, run))
                try:
                    async with asyncio.timeout_at(self._deadline_at) as deadline:
                        self._deadline = deadline
                        result = await self._result(session, run)
                    in_time = not wrap_up.done()
                finally:
                    wrap_up.cancel()
                    await asyncio.gather(wrap_up, return_exceptions=True)
        finally:
            self._ended = True
            self._deadline = None
        if result.completed:
            return TaskResult(result.text, finished=in_time)
        if result.stop_reason is StopReason.MAX_STEPS and result.text.strip():
            return TaskResult(result.text, finished=False)
        raise RuntimeError(f"The background task ended with {result.stop_reason}")

    async def steer(self, message: str) -> bool:
        """Add ``message`` to the running work; False once the work has ended."""
        if self._ended:
            return False
        session = self._session
        run = self._run
        if session is None or run is None:
            # The run begins with the message once its session is open.
            self._queued.append(message)
            return True
        return await steer_running_turn(session, run, message) is not None

    @asynccontextmanager
    async def waiting(self) -> AsyncGenerator[None]:
        """Stop the clock of the time limit while the work waits for the user."""
        loop = asyncio.get_running_loop()
        paused_at = loop.time()
        self._resumed.clear()
        deadline = self._deadline
        if deadline is not None:
            deadline.reschedule(None)
        try:
            yield
        finally:
            paused = loop.time() - paused_at
            self._wrap_up_at += paused
            self._deadline_at += paused
            if deadline is not None:
                deadline.reschedule(self._deadline_at)
            self._resumed.set()

    async def _wrap_up(self, session: Session, run: RunHandle[None]) -> None:
        loop = asyncio.get_running_loop()
        while True:
            await self._resumed.wait()
            remaining = self._wrap_up_at - loop.time()
            if remaining <= 0:
                break
            await asyncio.sleep(remaining)
        await steer_running_turn(session, run, _WRAP_UP)

    async def _result(self, session: Session, run: RunStream[None]) -> RunResult[None]:
        async for event in aiter(run):
            match event:
                case events.ApprovalNeededEvent(request_id=request_id):
                    await session.approvals.deny(request_id)
                case events.ModelRequestedEvent():
                    self._steps += 1
                    self._finish_note()
                case events.TextDeltaEvent(text=text):
                    self._writing.append(text)
                case events.ToolCallRequestedEvent(call=call):
                    self._recent_tools.append(call.name)
                case TurnResultEvent(result=result):
                    return result
        raise RuntimeError("The background task ended without a result")

    def _finish_note(self) -> None:
        note = "".join(self._writing).strip()
        if note:
            self._latest_note = note
        self._writing.clear()

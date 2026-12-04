import asyncio
from collections import deque
from collections.abc import AsyncGenerator, AsyncIterator, Iterable
from contextlib import (
    AbstractAsyncContextManager,
    AsyncExitStack,
    aclosing,
    asynccontextmanager,
)
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any

from harnessed import (
    Agent,
    AgentLoop,
    FinalStepPolicy,
    Plugin,
    RunResult,
    Session,
    events,
    hook,
)
from harnessed.context import ContextStrategy
from harnessed.errors import SessionStateError
from harnessed.events.stream import StreamItem, TurnResultEvent
from harnessed.hooks import Next, PreStep, StepDecision, ToolPolicy
from harnessed.kernel import Emit, Scope
from harnessed.models import Decision, Model, StopReason, UserMessage
from harnessed.runtime.handles import RunHandle, RunStream
from harnessed.sessions import SessionStore
from harnessed.tracing import traced

from .situation import VOICE_ORIGIN
from .threads import ThreadSettings, ThreadStore

# True while an isolated background turn runs, such as a routine or a check.
ISOLATED_TURN = ContextVar[bool]("cara.isolated_turn", default=False)

_STEERING_NOTICE = (
    "The user spoke during the last response. Apply their latest input "
    "to the ongoing request if it changes it. Reuse completed actions "
    "and tool results. Briefly reflect the changed detail in your answer "
    "so the user can hear what you understood. The voice layer handles "
    "standalone acknowledgements."
)
_ACKNOWLEDGED_NOTICE = (
    "While you worked on this request, the user already heard you say: "
    "“{text}” That only told them you are on it; it was not your answer. "
    "Finish the request and answer, without repeating what they heard."
)
_WITHDRAWN_NOTICE = (
    "The user had not finished speaking when you began on their last message. "
    "Disregard that message and anything you did for it; their complete "
    "message follows."
)

# A background task may take far more steps than a spoken turn. The last one is
# reserved for an answer, so a task that reaches the limit still reports.
_TASK_MAX_STEPS = 64
# How many of a task's latest tool calls its progress names.
_RECENT_TOOLS = 5
# How long a task may keep working after it was told to wrap up.
_WRAP_UP_GRACE = timedelta(seconds=90)
_WRAP_UP = (
    "<deadline>Your time for this task is up. Do not start further research. "
    "Give your final answer now from what you have found so far, and say what "
    "is still open.</deadline>"
)


class AgentStarted(Emit):
    """The configured channel can now accept input until shutdown."""


@dataclass(frozen=True, slots=True)
class PromptActivation:
    prompt: str
    room_id: str | None = None
    delivery: asyncio.Future[bool] | None = None
    verbatim: bool = False

    def finish(self, *, played: bool) -> None:
        if self.delivery is not None and not self.delivery.done():
            self.delivery.set_result(played)


class ProactivePrompts:
    """Prompts for turns the assistant starts on its own, such as a due reminder.

    Producers submit prompts at any time; the channel that runs the live
    thread takes them in order once it can start a turn.
    """

    def __init__(self) -> None:
        self._prompts: asyncio.Queue[PromptActivation] = asyncio.Queue()

    def submit(
        self, prompt: str, *, room_id: str | None = None, verbatim: bool = False
    ) -> PromptActivation:
        delivery = (
            asyncio.get_running_loop().create_future() if room_id is not None else None
        )
        scheduled = PromptActivation(prompt, room_id, delivery, verbatim)
        self._prompts.put_nowait(scheduled)
        return scheduled

    async def prompts(self) -> AsyncIterator[PromptActivation]:
        while True:
            yield await self._prompts.get()


class ThreadState(StrEnum):
    IDLE = "idle"
    RUNNING = "running"
    PAUSED = "paused"


class LiveThread:
    """The thread the assistant talks in, and the turn that runs on it.

    A turn belongs to the thread, not to its listener: closing a turn's events
    never ends it. ``pause`` holds the thread while the user speaks over it,
    ``resume`` continues with what they said, and ``stop`` ends the turn.

    A tentative turn starts before the user has surely finished speaking. It
    thinks ahead, but holds its tool calls until ``confirm``; ``withdraw`` ends
    it when the user went on speaking.

    With a store, the live thread continues the latest stored thread unless the
    settings say it is over, so the history survives closed voice conversations
    and restarts. When a turn starts a new thread, the next turn opens it.
    """

    def __init__(
        self,
        agent: Agent,
        thread_store: ThreadStore | None = None,
        thread_settings: ThreadSettings | None = None,
    ) -> None:
        self._agent = agent
        self._thread_store = thread_store
        if thread_settings is None:
            thread_settings = ThreadSettings()
        self._thread_settings = thread_settings
        self._resources = AsyncExitStack()
        self._session: Session | None = None
        self._thread_id: str | None = None
        self._thread_scope: str | None = None
        self._turn: _Turn | None = None
        self._paused = False
        # Cleared while a tentative turn is unconfirmed; see _ToolGate.
        self._tools_released = asyncio.Event()
        self._tools_released.set()
        # What the voice layer said for the running turn; see _AcknowledgementNote.
        self._acknowledged: list[str] = []

    @property
    def thread_id(self) -> str | None:
        """The open thread's ID, which is also its session's; None before a turn."""
        if self._session is None:
            return None
        return self._session.id

    @property
    def state(self) -> ThreadState:
        if self._paused:
            return ThreadState.PAUSED
        if self._turn is not None and not self._turn.ended:
            return ThreadState.RUNNING
        return ThreadState.IDLE

    async def start(
        self, prompt: str, *, tentative: bool = False
    ) -> AsyncGenerator[StreamItem[None]]:
        """Begin a turn on the idle thread and return its events.

        A tentative turn runs no tool until ``confirm`` or ``withdraw``.
        """
        self._expect(ThreadState.IDLE, "start a turn")
        session = await self._session_for_origin()
        if tentative:
            self._tools_released.clear()
        try:
            return await self._begin(session, prompt)
        except BaseException:
            self._tools_released.set()
            raise

    def acknowledged(self, text: str) -> None:
        """Note that the user heard ``text`` while the running turn works.

        Its next step learns of it, so the answer goes on from there instead
        of saying the same again.
        """
        if self.state is ThreadState.RUNNING:
            self._acknowledged.append(text)

    def confirm(self) -> None:
        """Let the tentative turn run its tools; the user has finished speaking."""
        self._tools_released.set()

    async def withdraw(self) -> None:
        """End the tentative turn because the user went on speaking."""
        await self.stop()
        await self.append_context(UserMessage(_WITHDRAWN_NOTICE))

    def pause(self) -> None:
        """Hold the thread while the user speaks over it.

        A running turn completes its current step and then waits. Nothing here
        waits for that, so capturing the user is never delayed.
        """
        self._paused = True
        if self._turn is not None:
            self._turn.hold()

    async def resume(self, correction: str) -> AsyncGenerator[StreamItem[None]]:
        """Continue the paused thread with what the user said meanwhile.

        A held turn applies the correction in its next step, and the returned
        events begin there. A turn that already ended is followed by a new one.
        """
        self._expect(ThreadState.PAUSED, "resume")
        session = await self._session_for_origin()
        notice = UserMessage(_STEERING_NOTICE)
        session.observe(notice, source="voice_steering")
        turn = self._turn
        if turn is not None and await turn.steer(correction):
            self._paused = False
            return self._until_ended(turn.events())
        await self.stop()
        return await self._begin(session, correction)

    async def close(self) -> None:
        self._session = None
        self._thread_id = None
        try:
            await self.stop()
        finally:
            await self._resources.aclose()

    async def stop(self) -> None:
        """End the running or held turn and return to idle."""
        turn = self._turn
        self._turn = None
        self._paused = False
        try:
            if turn is not None:
                await turn.stop()
        finally:
            # Released only now, so a held tool call of the stopped turn never runs.
            self._tools_released.set()

    async def append_context(self, message: UserMessage) -> None:
        if self._session is not None:
            await self._session.append_message(message)

    def _expect(self, state: ThreadState, action: str) -> None:
        if self.state is not state:
            raise RuntimeError(f"Cannot {action} while the thread is {self.state}")

    @traced
    async def _session_for_origin(self) -> Session:
        origin = VOICE_ORIGIN.get()
        thread_scope = origin.thread_scope if origin is not None else None
        if self._thread_scope != thread_scope:
            await self.close()
            self._thread_scope = thread_scope
        if self._session is None:
            manager = await self._open_session()
            session = await self._resources.enter_async_context(manager)
            # A process that died while a turn was held left its thread paused.
            await session.resume()
            tool_gate = _ToolGate(self._tools_released)
            await self._resources.enter_async_context(session.mount(tool_gate))
            note = _AcknowledgementNote(self._acknowledged)
            await self._resources.enter_async_context(session.mount(note))
            self._session = session
        return self._session

    async def _open_session(self) -> AbstractAsyncContextManager[Session]:
        store = self._thread_store
        if store is None:
            return self._agent.session()
        thread_id = await self._current_thread_id(store)
        self._thread_id = thread_id
        return self._agent.session(id=thread_id, store=store)

    async def _begin(
        self, session: Session, prompt: str
    ) -> AsyncGenerator[StreamItem[None]]:
        origin = VOICE_ORIGIN.get()
        if origin is not None:
            notice = UserMessage(f"Source room of this interaction: {origin.room_id}")
            session.observe(notice, source="voice_room")
        # Said for an earlier turn, it must not reach this one.
        self._acknowledged.clear()
        turn = _Turn(session, prompt)
        self._turn = turn
        await turn.admitted()
        return self._until_ended(turn.events())

    async def _until_ended(
        self, updates: AsyncGenerator[StreamItem[None]]
    ) -> AsyncGenerator[StreamItem[None]]:
        async with aclosing(updates) as stream:
            async for event in stream:
                yield event
        if await self._thread_replaced():
            await self.close()

    async def _current_thread_id(self, store: ThreadStore) -> str:
        latest = await store.latest_thread(scope=self._thread_scope)
        now = datetime.now().astimezone()
        if latest is None or self._thread_settings.starts_new_thread(
            latest.last_active_at, now
        ):
            return await store.start_thread(scope=self._thread_scope)
        return latest.thread_id

    async def _thread_replaced(self) -> bool:
        store = self._thread_store
        if store is None or self._thread_id is None:
            return False
        latest = await store.latest_thread(scope=self._thread_scope)
        return latest is not None and latest.thread_id != self._thread_id


class _ToolGate(Plugin):
    """Hold every tool call of the live thread while a tentative turn is unconfirmed.

    The model may already answer, but nothing acts on the world before the user
    has finished speaking.
    """

    def __init__(self, released: asyncio.Event) -> None:
        super().__init__()
        # Passed in, since harnessed activates its own instance from these arguments.
        self._released = released

    @hook(ToolPolicy)
    async def _wait_for_release(
        self, event: ToolPolicy, next_: Next[Decision]
    ) -> Decision:
        await self._released.wait()
        return await next_()


class _AcknowledgementNote(Plugin):
    """Tell the next step of the live thread what the user already heard for its turn."""

    def __init__(self, acknowledged: list[str]) -> None:
        super().__init__()
        # Passed in, since harnessed activates its own instance from these arguments.
        self._acknowledged = acknowledged

    @hook(PreStep)
    async def _note_acknowledged(
        self, event: PreStep, next_: Next[StepDecision]
    ) -> StepDecision:
        if self._acknowledged:
            text = " ".join(self._acknowledged)
            self._acknowledged.clear()
            notice = UserMessage(_ACKNOWLEDGED_NOTICE.format(text=text))
            event.session.observe(notice, source="voice_acknowledgement")
        return await next_()


class _Turn:
    """One session run and its observation, which lasts as long as the run.

    The run is observed even while nobody listens, so its approvals stay
    answered and the session never drops a listener that fell behind.
    """

    def __init__(self, session: Session, prompt: str) -> None:
        self._session = session
        self._run: RunStream[None] | None = None
        self._admitted = asyncio.Event()
        self._events: asyncio.Queue[StreamItem[None]] = asyncio.Queue()
        self._failure: Exception | None = None
        self._hold: asyncio.Task[None] | None = None
        self._correction_id: str | None = None
        self._observation = asyncio.create_task(self._observe(prompt))

    @property
    def ended(self) -> bool:
        return self._observation.done()

    async def admitted(self) -> None:
        """Wait until the session accepted the prompt, raising what rejected it."""
        await self._admitted.wait()
        if self._run is None and self._failure is not None:
            raise self._failure

    async def events(self) -> AsyncGenerator[StreamItem[None]]:
        """Yield what the run did since it began or was last corrected."""
        queue = self._events
        while True:
            try:
                event = await queue.get()
            except asyncio.QueueShutDown:
                break
            yield event
        if self._failure is not None:
            raise self._failure

    def hold(self) -> None:
        """Ask the session to wait at its next step boundary."""
        if self.ended or self._hold is not None:
            return
        # Started eagerly, so the request is in line before a later resume.
        loop = asyncio.get_running_loop()
        self._hold = asyncio.eager_task_factory(loop, self._session.pause())

    async def steer(self, correction: str) -> bool:
        """Give the held run the correction; False when the run already ended."""
        await self._admitted.wait()
        run = self._run
        if run is None or run.done():
            return False
        correction_id = await _steer_running_turn(self._session, run, correction)
        if correction_id is None:
            return False
        # Playback of the earlier steps was interrupted. Only the revised ones count.
        self._events = asyncio.Queue()
        self._correction_id = correction_id
        await self._release()
        return True

    async def stop(self) -> None:
        """Cancel the run and end its observation."""
        try:
            await self._admitted.wait()
            await self._release()
            if self._run is not None:
                await self._run.cancel()
        finally:
            self._observation.cancel()
            await asyncio.gather(self._observation, return_exceptions=True)

    async def _observe(self, prompt: str) -> None:
        try:
            async with self._session.stream(prompt) as run:
                self._run = run
                self._admitted.set()
                updates = _updates(self._session, aiter(run))
                async with aclosing(updates) as stream:
                    async for event in stream:
                        self._record(event)
        except Exception as error:  # noqa: BLE001 - propagate run failures to listeners
            self._failure = error
        finally:
            self._admitted.set()
            self._events.shutdown()

    def _record(self, event: StreamItem[None]) -> None:
        correction_id = self._correction_id
        if correction_id is not None:
            if not _requests_with(event, correction_id):
                return
            self._correction_id = None
        self._events.put_nowait(event)

    async def _release(self) -> None:
        hold = self._hold
        self._hold = None
        if hold is None:
            return
        try:
            await self._session.resume()
        finally:
            await asyncio.gather(hold, return_exceptions=True)


class IsolatedTurns:
    """Run single turns in fresh sessions that no thread records.

    Background work such as a routine uses them, so its tool calls stay out of
    the live thread. While such a turn runs, ``ISOLATED_TURN`` is true, so
    plugins can keep what belongs to the user's thread out of it.
    """

    def __init__(self, agent: Agent) -> None:
        self._agent = agent

    async def run(self, prompt: str) -> str:
        """Run ``prompt`` to completion and return the assistant's final text."""
        result = await self._result(prompt, None)
        return result.text

    async def answer[T](self, prompt: str, output: type[T]) -> T:
        """Run ``prompt`` to completion and return its validated structured answer."""
        result = await self._result(prompt, output)
        return result.output

    async def _result(self, prompt: str, output: type[Any] | None) -> RunResult[Any]:
        result: RunResult[Any] | None = None
        token = ISOLATED_TURN.set(True)
        try:
            async with (
                self._agent.session() as session,
                session.stream(prompt, output=output) as run,
            ):
                async for event in _updates(session, aiter(run)):
                    if isinstance(event, TurnResultEvent):
                        result = event.result
        finally:
            ISOLATED_TURN.reset(token)
        if result is None:
            raise RuntimeError("The isolated turn ended without a result")
        return result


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

    def __init__(self, agent: Agent) -> None:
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
        agent: Agent,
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
                    await _steer_running_turn(session, run, message)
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
        return await _steer_running_turn(session, run, message) is not None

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
        await _steer_running_turn(session, run, _WRAP_UP)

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


class CaraAgent:
    """Compose process-lifetime channel plugins and session-lifetime model tools.

    ``task_plugins`` are the tools of background tasks. They are separate from
    ``plugins`` so that a task cannot speak, switch devices or hand off further
    tasks.
    """

    def __init__(
        self,
        model: Model | str,
        *,
        plugins: Iterable[Plugin] = (),
        task_plugins: Iterable[Plugin] = (),
        runtime_plugins: Iterable[Plugin] = (),
        proactive_prompts: ProactivePrompts | None = None,
        instructions: str | None = None,
        context: ContextStrategy | None = None,
        thread_store: ThreadStore | None = None,
        thread_settings: ThreadSettings | None = None,
    ) -> None:
        self._agent = Agent(
            model=model,
            plugins=tuple(plugins),
            instructions=instructions,
            context=context,
        )
        task_loop = AgentLoop(
            max_steps=_TASK_MAX_STEPS, final_step=FinalStepPolicy.SUMMARIZE
        )
        self._task_agent = Agent(
            model=model,
            plugins=tuple(task_plugins),
            context=context,
            loop=task_loop,
        )
        self._runtime_plugins = tuple(runtime_plugins)
        self._proactive_prompts = (
            ProactivePrompts() if proactive_prompts is None else proactive_prompts
        )
        self._thread_store = thread_store
        self._thread_settings = thread_settings

    async def run(self) -> None:
        async with Scope() as scope:
            if self._thread_store is not None:
                await scope.enter(self._thread_store)
            live_thread = LiveThread(
                self._agent, self._thread_store, self._thread_settings
            )
            scope.provide(LiveThread, live_thread)
            scope.effect(live_thread.close)
            scope.provide(ProactivePrompts, self._proactive_prompts)
            isolated_turns = IsolatedTurns(self._agent)
            scope.provide(IsolatedTurns, isolated_turns)
            background_work = BackgroundWork(self._task_agent)
            scope.provide(BackgroundWork, background_work)
            await scope.install(self._runtime_plugins, strict=True)
            started = AgentStarted()
            await scope.dispatch(started)


async def _steer_running_turn(
    session: Session, run: RunHandle[None], prompt: str
) -> str | None:
    """Add ``prompt`` to the running turn; return its message id, or None once it ended."""
    try:
        item = await session.inbox.steer(prompt, during_run=run.id)
    except SessionStateError:
        # A committed turn can still be notifying hooks before its handle resolves.
        if not run.done() and not any(
            turn.closed and turn.start.input_id == run.id
            for turn in reversed(session.log.turns)
        ):
            raise
        return None
    return item.id


def _requests_with(event: StreamItem[None], message_id: str) -> bool:
    return isinstance(event, events.ModelRequestedEvent) and any(
        isinstance(message, UserMessage) and message.id == message_id
        for message in event.request.messages
    )


async def _updates[T](
    session: Session, stream: AsyncIterator[StreamItem[T]]
) -> AsyncGenerator[StreamItem[T]]:
    async for event in stream:
        if isinstance(event, events.ApprovalNeededEvent):
            await session.approvals.deny(event.request_id)
        elif isinstance(event, TurnResultEvent) and not event.result.completed:
            raise RuntimeError(f"Agent turn ended with {event.result.stop_reason}")
        else:
            yield event

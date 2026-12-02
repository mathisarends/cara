import asyncio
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
from typing import Any

from harnessed import (
    Agent,
    AgentLoop,
    FinalStepPolicy,
    Plugin,
    RunResult,
    Session,
    events,
)
from harnessed.context import ContextStrategy
from harnessed.errors import SessionStateError
from harnessed.events.stream import StreamItem, TurnResultEvent
from harnessed.kernel import Emit, Scope
from harnessed.models import Model, StopReason, UserMessage
from harnessed.runtime.handles import RunHandle

from .situation import VOICE_ORIGIN
from .threads import ThreadSettings, ThreadStore

# True while an isolated background turn runs, such as a routine or a check.
ISOLATED_TURN = ContextVar[bool]("cara.isolated_turn", default=False)

# A background task may take far more steps than a spoken turn. The last one is
# reserved for an answer, so a task that reaches the limit still reports.
_TASK_MAX_STEPS = 64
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
    conversation takes them in order once it can start a turn.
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


class Conversation:
    """One live conversation. Device plugins can outlive several conversations.

    With a store, each conversation continues the latest thread unless the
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
        self._active_run: RunHandle[None] | None = None
        self._held_run: RunHandle[None] | None = None

    async def _session_for_origin(self) -> Session:
        origin = VOICE_ORIGIN.get()
        thread_scope = origin.thread_scope if origin is not None else None
        if self._thread_scope != thread_scope:
            await self.close()
            self._thread_scope = thread_scope
        if self._session is None:
            manager = await self._open_session()
            self._session = await self._resources.enter_async_context(manager)
        return self._session

    @asynccontextmanager
    async def stream(
        self, prompt: str
    ) -> AsyncGenerator[AsyncIterator[StreamItem[None]]]:
        session = await self._session_for_origin()
        held = self._held_run
        self._held_run = None
        if held is not None and not held.done():
            await held.cancel()
        origin = VOICE_ORIGIN.get()
        if origin is not None:
            notice = UserMessage(f"Source room of this interaction: {origin.room_id}")
            session.observe(notice, source="voice_room")
        async with session.stream(prompt) as run:
            self._active_run = run
            try:
                updates = _updates(session, aiter(run))
                async with aclosing(updates) as stream:
                    yield stream
            finally:
                await self._release_run(run)
        if await self._thread_replaced():
            await self.close()

    def detach_playback(self) -> None:
        """Keep the session-owned run alive while voice captures an interruption."""
        self._held_run = self._active_run

    @asynccontextmanager
    async def steer(
        self, correction: str
    ) -> AsyncGenerator[AsyncIterator[StreamItem[None]]]:
        """Deliver a correction to the interrupted run, or follow up if it finished."""
        session = await self._session_for_origin()
        notice = UserMessage(
            "The user spoke during the last response. Apply their latest input "
            "to the ongoing request if it changes it. Reuse completed actions "
            "and tool results. Briefly reflect the changed detail in your answer "
            "so the user can hear what you understood. The voice layer handles "
            "standalone acknowledgements."
        )
        session.observe(notice, source="voice_steering")
        held = self._held_run
        if (
            held is None
            or held.done()
            or not await _steer_running_turn(session, held, correction)
        ):
            self._held_run = None
            async with self.stream(correction) as updates:
                yield updates
            return
        self._held_run = None
        try:
            async with aclosing(_steered_answer(held)) as answer:
                yield answer
        finally:
            await self._release_run(held)
        if await self._thread_replaced():
            await self.close()

    async def _release_run(self, run: RunHandle[None]) -> None:
        if self._held_run is run:
            return
        self._active_run = None
        if not run.done():
            await run.cancel()

    async def _open_session(self) -> AbstractAsyncContextManager[Session]:
        store = self._thread_store
        if store is None:
            return self._agent.session()
        thread_id = await self._current_thread_id(store)
        self._thread_id = thread_id
        return self._agent.session(id=thread_id, store=store)

    async def append_context(self, message: UserMessage) -> None:
        if self._session is not None:
            await self._session.append_message(message)

    async def close(self) -> None:
        run = self._active_run
        self._held_run = None
        self._active_run = None
        self._session = None
        self._thread_id = None
        try:
            if run is not None and not run.done():
                await run.cancel()
        finally:
            await self._resources.aclose()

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


class IsolatedTurns:
    """Run single turns in fresh sessions that no thread records.

    Background work such as a routine uses them, so its tool calls stay out of
    the live conversation. While such a turn runs, ``ISOLATED_TURN`` is true,
    so plugins can keep what belongs to the user's conversation out of it.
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


class BackgroundWork:
    """Work on tasks the conversation handed off, in fresh sessions no thread records.

    The work runs on its own agent, so a task has the tools to research and
    none that act on the conversation it left. Once ``time_limit`` has passed,
    the model is told to answer with what it has; if it is still working a
    grace period later, the work is cancelled.
    """

    def __init__(self, agent: Agent) -> None:
        self._agent = agent

    async def run(self, task: str, time_limit: timedelta) -> TaskResult:
        """Work on ``task`` and return its answer; raises ``TimeoutError`` without one."""
        deadline = time_limit + _WRAP_UP_GRACE
        async with (
            self._agent.session() as session,
            session.stream(task) as run,
        ):
            reminder = _wrap_up_after(session, run, time_limit)
            wrap_up = asyncio.create_task(reminder)
            try:
                async with asyncio.timeout(deadline.total_seconds()):
                    result = await _task_result(session, run)
                in_time = not wrap_up.done()
            finally:
                wrap_up.cancel()
                await asyncio.gather(wrap_up, return_exceptions=True)
        if result.completed:
            return TaskResult(result.text, finished=in_time)
        if result.stop_reason is StopReason.MAX_STEPS and result.text.strip():
            return TaskResult(result.text, finished=False)
        raise RuntimeError(f"The background task ended with {result.stop_reason}")


class CaraAgent:
    """Compose process-lifetime channel plugins and conversation-lifetime model tools.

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
            conversation = Conversation(
                self._agent, self._thread_store, self._thread_settings
            )
            scope.provide(Conversation, conversation)
            scope.effect(conversation.close)
            scope.provide(ProactivePrompts, self._proactive_prompts)
            isolated_turns = IsolatedTurns(self._agent)
            scope.provide(IsolatedTurns, isolated_turns)
            background_work = BackgroundWork(self._task_agent)
            scope.provide(BackgroundWork, background_work)
            await scope.install(self._runtime_plugins, strict=True)
            started = AgentStarted()
            await scope.dispatch(started)


async def _wrap_up_after(
    session: Session, run: RunHandle[None], time_limit: timedelta
) -> None:
    await asyncio.sleep(time_limit.total_seconds())
    await _steer_running_turn(session, run, _WRAP_UP)


async def _task_result(session: Session, run: RunHandle[None]) -> RunResult[None]:
    async for event in aiter(run):
        match event:
            case events.ApprovalNeededEvent(request_id=request_id):
                await session.approvals.deny(request_id)
            case TurnResultEvent(result=result):
                return result
    raise RuntimeError("The background task ended without a result")


async def _steer_running_turn(
    session: Session, run: RunHandle[None], prompt: str
) -> bool:
    try:
        await session.inbox.steer(prompt, during_run=run.id)
    except SessionStateError:
        # A committed turn can still be notifying hooks before its handle resolves.
        if not run.done() and not any(
            turn.closed and turn.start.input_id == run.id
            for turn in reversed(session.log.turns)
        ):
            raise
        return False
    return True


async def _steered_answer(run: RunHandle[None]) -> AsyncGenerator[StreamItem[None]]:
    # Playback of the earlier step was interrupted. Only speak the revised result.
    result = await run.result()
    if not result.completed:
        raise RuntimeError(f"Agent turn ended with {result.stop_reason}")
    yield events.TextDeltaEvent(run.id, result.text)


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

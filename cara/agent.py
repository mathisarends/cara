import asyncio
from collections.abc import AsyncGenerator, AsyncIterator, Iterable
from contextlib import (
    AbstractAsyncContextManager,
    AsyncExitStack,
    aclosing,
    asynccontextmanager,
)
from dataclasses import dataclass
from datetime import datetime

from harnessed import Agent, Plugin, Session, events
from harnessed.context import ContextStrategy
from harnessed.events.stream import StreamItem, TurnResultEvent
from harnessed.kernel import Emit, Scope
from harnessed.models import Model, UserMessage

from cara.situation.rooms import VOICE_ORIGIN
from cara.threads import ThreadSettings, ThreadStore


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

    @asynccontextmanager
    async def stream(
        self, prompt: str
    ) -> AsyncGenerator[AsyncIterator[StreamItem[None]]]:
        origin = VOICE_ORIGIN.get()
        thread_scope = origin.thread_scope if origin is not None else None
        if self._thread_scope != thread_scope:
            await self.close()
            self._thread_scope = thread_scope
        if self._session is None:
            manager = await self._open_session()
            self._session = await self._resources.enter_async_context(manager)
        session = self._session
        if origin is not None:
            notice = UserMessage(f"Source room of this interaction: {origin.room_id}")
            session.observe(notice, source="voice_room")
        async with session.stream(prompt) as run:
            try:
                updates = _updates(session, aiter(run))
                async with aclosing(updates) as stream:
                    yield stream
            finally:
                if not run.done():
                    await run.cancel()
        if await self._thread_replaced():
            await self.close()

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
        self._session = None
        self._thread_id = None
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
    the live conversation.
    """

    def __init__(self, agent: Agent) -> None:
        self._agent = agent

    async def run(self, prompt: str) -> str:
        """Run ``prompt`` to completion and return the assistant's final text."""
        text = ""
        async with self._agent.session() as session, session.stream(prompt) as run:
            async for event in _updates(session, aiter(run)):
                if isinstance(event, TurnResultEvent):
                    text = event.result.text
        return text


class CaraAgent:
    """Compose process-lifetime channel plugins and conversation-lifetime model tools."""

    def __init__(
        self,
        model: Model | str,
        *,
        plugins: Iterable[Plugin] = (),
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
            await scope.install(self._runtime_plugins, strict=True)
            started = AgentStarted()
            await scope.dispatch(started)


async def _updates(
    session: Session, stream: AsyncIterator[StreamItem[None]]
) -> AsyncGenerator[StreamItem[None]]:
    async for event in stream:
        if isinstance(event, events.ApprovalNeededEvent):
            await session.approvals.deny(event.request_id)
        elif isinstance(event, TurnResultEvent) and not event.result.completed:
            raise RuntimeError(f"Agent turn ended with {event.result.stop_reason}")
        else:
            yield event

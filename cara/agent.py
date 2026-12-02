from collections.abc import AsyncGenerator, AsyncIterator, Iterable
from contextlib import (
    AbstractAsyncContextManager,
    AsyncExitStack,
    aclosing,
    asynccontextmanager,
)
from datetime import datetime

from harnessed import Agent, Plugin, Session, events
from harnessed.context import ContextStrategy
from harnessed.events.stream import StreamItem, TurnResultEvent
from harnessed.kernel import Emit, Scope
from harnessed.models import Model, UserMessage

from cara.conversations import ConversationSettings, ConversationStore


class AgentStarted(Emit):
    """The configured channel can now accept input until shutdown."""


class Conversation:
    """One live conversation. Device plugins can outlive several conversations.

    With a store, each opening resumes the most recent stored conversation
    unless the settings say it is over, so the history survives closed voice
    conversations and restarts. When a turn starts a new stored conversation,
    the next turn opens it.
    """

    def __init__(
        self,
        agent: Agent,
        conversation_store: ConversationStore | None = None,
        conversation_settings: ConversationSettings | None = None,
    ) -> None:
        self._agent = agent
        self._conversation_store = conversation_store
        if conversation_settings is None:
            conversation_settings = ConversationSettings()
        self._conversation_settings = conversation_settings
        self._resources = AsyncExitStack()
        self._session: Session | None = None
        self._conversation_id: str | None = None

    @asynccontextmanager
    async def stream(
        self, prompt: str
    ) -> AsyncGenerator[AsyncIterator[StreamItem[None]]]:
        if self._session is None:
            manager = await self._open_session()
            self._session = await self._resources.enter_async_context(manager)
        session = self._session
        async with session.stream(prompt) as run:
            try:
                updates = _updates(session, aiter(run))
                async with aclosing(updates) as stream:
                    yield stream
            finally:
                if not run.done():
                    await run.cancel()
        if await self._conversation_replaced():
            await self.close()

    async def _open_session(self) -> AbstractAsyncContextManager[Session]:
        store = self._conversation_store
        if store is None:
            return self._agent.session()
        conversation_id = await self._current_conversation_id(store)
        self._conversation_id = conversation_id
        return self._agent.session(id=conversation_id, store=store)

    async def _current_conversation_id(self, store: ConversationStore) -> str:
        latest = await store.latest_conversation()
        now = datetime.now().astimezone()
        if latest is None or self._conversation_settings.starts_new_conversation(
            latest.last_active_at, now
        ):
            return await store.start_conversation()
        return latest.conversation_id

    async def _conversation_replaced(self) -> bool:
        store = self._conversation_store
        if store is None or self._conversation_id is None:
            return False
        latest = await store.latest_conversation()
        return latest is not None and latest.conversation_id != self._conversation_id

    async def append_context(self, message: UserMessage) -> None:
        if self._session is not None:
            await self._session.append_message(message)

    async def close(self) -> None:
        self._session = None
        self._conversation_id = None
        await self._resources.aclose()


class CaraAgent:
    """Compose process-lifetime channel plugins and conversation-lifetime model tools."""

    def __init__(
        self,
        model: Model | str,
        *,
        plugins: Iterable[Plugin] = (),
        runtime_plugins: Iterable[Plugin] = (),
        instructions: str | None = None,
        context: ContextStrategy | None = None,
        conversation_store: ConversationStore | None = None,
        conversation_settings: ConversationSettings | None = None,
    ) -> None:
        self._agent = Agent(
            model=model,
            plugins=tuple(plugins),
            instructions=instructions,
            context=context,
        )
        self._runtime_plugins = tuple(runtime_plugins)
        self._conversation_store = conversation_store
        self._conversation_settings = conversation_settings

    async def run(self) -> None:
        async with Scope() as scope:
            if self._conversation_store is not None:
                await scope.enter(self._conversation_store)
            conversation = Conversation(
                self._agent, self._conversation_store, self._conversation_settings
            )
            scope.provide(Conversation, conversation)
            scope.effect(conversation.close)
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

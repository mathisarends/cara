from collections.abc import AsyncGenerator, AsyncIterator, Iterable
from contextlib import AsyncExitStack, aclosing, asynccontextmanager

from harnessed import Agent, Plugin, Session, events
from harnessed.events.stream import StreamItem, TurnResultEvent
from harnessed.kernel import Emit, PluginBase, Scope
from harnessed.models import Model, UserMessage


class AgentStarted(Emit):
    """The configured channel can now accept input until shutdown."""


class Conversation:
    """One live conversation. Device plugins can outlive several conversations."""

    def __init__(self, agent: Agent) -> None:
        self._agent = agent
        self._resources = AsyncExitStack()
        self._session: Session | None = None

    @asynccontextmanager
    async def stream(
        self, prompt: str
    ) -> AsyncGenerator[AsyncIterator[StreamItem[None]]]:
        if self._session is None:
            manager = self._agent.session()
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

    async def append_context(self, message: UserMessage) -> None:
        if self._session is not None:
            await self._session.append_message(message)

    async def close(self) -> None:
        self._session = None
        await self._resources.aclose()


class CaraAgent:
    """Compose process-lifetime channel plugins and conversation-lifetime model tools."""

    def __init__(
        self,
        model: Model | str,
        *,
        plugins: Iterable[PluginBase],
        instructions: str | None = None,
    ) -> None:
        recipes = tuple(plugins)
        agent_plugins = [recipe for recipe in recipes if isinstance(recipe, Plugin)]
        self._agent = Agent(
            model=model, plugins=agent_plugins, instructions=instructions
        )
        self._channel_plugins = tuple(
            recipe for recipe in recipes if not isinstance(recipe, Plugin)
        )

    async def run(self) -> None:
        async with Scope() as scope:
            conversation = Conversation(self._agent)
            scope.provide(Conversation, conversation)
            scope.effect(conversation.close)
            await scope.install(self._channel_plugins, strict=True)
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

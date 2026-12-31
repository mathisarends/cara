from collections.abc import Iterable

from harnessed import Agent, Plugin, PluginScope
from harnessed.kernel import Emit, Scope

from cara.conversations import ConversationSettings, ConversationStore

from .conversation import Conversation
from .isolated import IsolatedTurns
from .proactive import ProactivePrompts


class AgentStarted(Emit):
    pass


class ConversationHost(Plugin):
    def __init__(
        self,
        conversation_agent: Agent,
        proactive_prompts: ProactivePrompts,
        *,
        conversation_store: ConversationStore | None = None,
        conversation_settings: ConversationSettings | None = None,
    ) -> None:
        super().__init__()
        self._conversation_agent = conversation_agent
        self._proactive_prompts = proactive_prompts
        self._conversation_store = conversation_store
        self._conversation_settings = conversation_settings

    async def setup(self, scope: PluginScope) -> None:
        if self._conversation_store is not None:
            await scope.enter(self._conversation_store)
            scope.provide(ConversationStore, self._conversation_store)
        conversation = Conversation(
            self._conversation_agent,
            self._conversation_store,
            self._conversation_settings,
        )
        scope.provide(Conversation, conversation)
        isolated_turns = IsolatedTurns(self._conversation_agent)
        scope.provide(IsolatedTurns, isolated_turns)
        scope.provide(ProactivePrompts, self._proactive_prompts)


async def run_channels(host_plugins: Iterable[Plugin]) -> None:
    async with Scope() as scope:
        await scope.install(host_plugins, strict=True, settle=True)
        scope.effect(scope[Conversation].close)
        started = AgentStarted()
        await scope.dispatch(started)

from harnessed import Agent, AgentBinder, Host, Plugin, PluginScope, needs
from harnessed.kernel import Emit

from cara.threads import ThreadSettings, ThreadStore

from .isolated import IsolatedTurns
from .live_thread import LiveThread
from .proactive import ProactivePrompts


class AgentStarted(Emit):
    """The configured channel can now accept input until shutdown."""


class Channels:
    """Start the channels through which the user reaches Cara, such as her voice."""

    def __init__(self, scope: PluginScope) -> None:
        self._scope = scope

    async def run(self) -> None:
        """Let every channel take input; return once the last one has ended."""
        started = AgentStarted()
        await self._scope.dispatch(started)


class Conversations(Plugin):
    """Keep Cara's conversations on the host: the live thread and isolated turns.

    ``conversation_agent`` answers the user and runs the turns no thread records.
    Every session opens on the host, so its plugins find the host's services.
    """

    _agent_binder = needs(AgentBinder)

    def __init__(
        self,
        conversation_agent: Agent,
        *,
        thread_store: ThreadStore | None = None,
        thread_settings: ThreadSettings | None = None,
    ) -> None:
        super().__init__()
        self._conversation_agent = conversation_agent
        self._thread_store = thread_store
        self._thread_settings = thread_settings

    async def setup(self, scope: PluginScope) -> None:
        if self._thread_store is not None:
            await scope.enter(self._thread_store)
            scope.provide(ThreadStore, self._thread_store)
        bound_agent = self._agent_binder.bind(self._conversation_agent)
        live_thread = LiveThread(
            bound_agent, self._thread_store, self._thread_settings
        )
        scope.effect(live_thread.close)
        scope.provide(LiveThread, live_thread)
        isolated_turns = IsolatedTurns(bound_agent)
        scope.provide(IsolatedTurns, isolated_turns)
        proactive_prompts = ProactivePrompts()
        scope.provide(ProactivePrompts, proactive_prompts)
        channels = Channels(scope)
        scope.provide(Channels, channels)


async def run_channels(host: Host) -> None:
    """Start ``host`` and run Cara's channels on it until they end."""
    async with host:
        channels = host[Channels]
        await channels.run()

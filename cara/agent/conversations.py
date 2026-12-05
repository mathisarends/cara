from harnessed import Agent, AgentBinder, Host, Plugin, PluginScope, needs, observes
from harnessed.kernel import Emit

from cara.threads import THREAD_CONTINUATION, ThreadSettings, ThreadStore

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

    ``conversation`` answers the user and runs the turns no thread records.
    Every session opens on the host, so its plugins find the host's services.
    A plugin that provides ``THREAD_CONTINUATION`` judges whether a prompt
    continues the latest thread; install it first, since its arrival restarts
    this plugin.
    """

    _agent_binder = needs(AgentBinder)
    _thread_continuation = observes(THREAD_CONTINUATION)

    def __init__(
        self,
        conversation: Agent,
        *,
        thread_store: ThreadStore | None = None,
        thread_settings: ThreadSettings | None = None,
    ) -> None:
        super().__init__()
        self._conversation = conversation
        self._thread_store = thread_store
        self._thread_settings = thread_settings

    async def setup(self, scope: PluginScope) -> None:
        if self._thread_store is not None:
            await scope.enter(self._thread_store)
            scope.provide(ThreadStore, self._thread_store)
        conversation = self._agent_binder.bind(self._conversation)
        live_thread = LiveThread(
            conversation,
            self._thread_store,
            self._thread_settings,
            thread_continuation=self._thread_continuation,
        )
        scope.effect(live_thread.close)
        scope.provide(LiveThread, live_thread)
        isolated_turns = IsolatedTurns(conversation)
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

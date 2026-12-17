from collections.abc import Iterable

from harnessed import Agent, Plugin, PluginScope
from harnessed.kernel import Emit, Scope

from cara.threads import ThreadSettings, ThreadStore

from .isolated import IsolatedTurns
from .live_thread import LiveThread
from .proactive import ProactivePrompts


class AgentStarted(Emit):
    """The configured channel can now accept input until shutdown."""


class Conversations(Plugin):
    """Keep the live thread and isolated turns available to Cara's channels."""

    def __init__(
        self,
        conversation_agent: Agent,
        proactive_prompts: ProactivePrompts,
        *,
        thread_store: ThreadStore | None = None,
        thread_settings: ThreadSettings | None = None,
    ) -> None:
        super().__init__()
        self._conversation_agent = conversation_agent
        self._proactive_prompts = proactive_prompts
        self._thread_store = thread_store
        self._thread_settings = thread_settings

    async def setup(self, scope: PluginScope) -> None:
        if self._thread_store is not None:
            await scope.enter(self._thread_store)
            scope.provide(ThreadStore, self._thread_store)
        live_thread = LiveThread(
            self._conversation_agent, self._thread_store, self._thread_settings
        )
        scope.provide(LiveThread, live_thread)
        isolated_turns = IsolatedTurns(self._conversation_agent)
        scope.provide(IsolatedTurns, isolated_turns)
        scope.provide(ProactivePrompts, self._proactive_prompts)


async def run_channels(host_plugins: Iterable[Plugin]) -> None:
    """Own devices and background jobs for the lifetime of the channels."""
    async with Scope() as scope:
        await scope.install(host_plugins, strict=True, settle=True)
        # Register last so the session closes before the services it shares.
        scope.effect(scope[LiveThread].close)
        started = AgentStarted()
        await scope.dispatch(started)

from collections.abc import Iterable

from harnessed import Agent, AgentLoop, FinalStepPolicy, Plugin
from harnessed.context import ContextStrategy
from harnessed.kernel import Emit, Scope
from harnessed.models import Model

from cara.threads import ThreadSettings, ThreadStore

from .background import BackgroundWork
from .isolated import IsolatedTurns
from .live_thread import LiveThread
from .proactive import ProactivePrompts

# A background task may take far more steps than a spoken turn. The last one is
# reserved for an answer, so a task that reaches the limit still reports.
_TASK_MAX_STEPS = 64


class AgentStarted(Emit):
    """The configured channel can now accept input until shutdown."""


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

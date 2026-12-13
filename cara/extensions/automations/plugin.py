import asyncio
import logging

from harnessed import Plugin, PluginScope, needs

from cara.agent import IsolatedTurns, ProactivePrompts

from .alarm_planner import AlarmPlanner
from .background_tasks import BackgroundTasks
from .scheduler import Scheduler

logger = logging.getLogger(__name__)


class Automations(Plugin):
    """Carry out due automations for as long as the agent runs.

    It provides the ``Scheduler`` to the plugins that schedule and inspect them.
    """

    _proactive_prompts = needs(ProactivePrompts)
    _isolated_turns = needs(IsolatedTurns)

    def __init__(self, scheduler: Scheduler) -> None:
        super().__init__()
        self._scheduler = scheduler

    async def setup(self, scope: PluginScope) -> None:
        await scope.enter(self._scheduler)
        scope.provide(Scheduler, self._scheduler)
        scope.provide(AlarmPlanner, self._scheduler.alarm_planner)
        scope.provide(BackgroundTasks, self._scheduler.background_tasks)
        runner = self._scheduler.run(self._proactive_prompts, self._isolated_turns)
        task = asyncio.create_task(runner, name="automations")
        task.add_done_callback(_report_failure)
        scope.effect(lambda: _stop(task))


async def _stop(task: asyncio.Task[None]) -> None:
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


def _report_failure(task: asyncio.Task[None]) -> None:
    if not task.cancelled() and (error := task.exception()) is not None:
        logger.error("The automation scheduler stopped", exc_info=error)

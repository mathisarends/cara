import asyncio
import logging

from harnessed import Plugin, PluginScope, needs

from cara.agent import IsolatedTurns

from .heartbeat import Heartbeat

logger = logging.getLogger(__name__)


class HeartbeatChecks(Plugin):
    _isolated_turns = needs(IsolatedTurns)

    def __init__(self, heartbeat: Heartbeat) -> None:
        super().__init__()
        self._heartbeat = heartbeat

    async def setup(self, scope: PluginScope) -> None:
        checks = self._heartbeat.run(self._isolated_turns)
        task = asyncio.create_task(checks, name="heartbeat")
        task.add_done_callback(_report_failure)
        scope.effect(lambda: _stop(task))


async def _stop(task: asyncio.Task[None]) -> None:
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


def _report_failure(task: asyncio.Task[None]) -> None:
    if not task.cancelled() and (error := task.exception()) is not None:
        logger.error("The heartbeat stopped", exc_info=error)

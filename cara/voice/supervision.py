import asyncio
import logging
from collections.abc import Callable, Coroutine

from .signals import StopRequested

logger = logging.getLogger(__name__)


class PumpSupervisor:
    """Runs a session's background pumps and asks to stop once one ends."""

    def __init__(self, notify: Callable[[StopRequested], None]) -> None:
        self._notify = notify
        self._tasks: set[asyncio.Task[None]] = set()

    def supervise(
        self,
        description: str,
        pump: Coroutine[None, None, None],
        *,
        ends_session: bool = True,
    ) -> None:
        task = asyncio.create_task(
            self._run_pump(description, pump, ends_session=ends_session),
            name=f"voice-{description.lower().replace(' ', '-')}",
        )
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def cancel(self) -> None:
        tasks = tuple(self._tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _run_pump(
        self,
        description: str,
        pump: Coroutine[None, None, None],
        *,
        ends_session: bool,
    ) -> None:
        try:
            await pump
        except asyncio.CancelledError:
            raise
        except Exception as error:  # noqa: BLE001 - transport the original error to the session
            logger.error("The %s failed", description)
            self._notify(StopRequested(error))
            return
        if ends_session:
            logger.info("The %s ended; stopping the voice session", description)
            self._notify(StopRequested())

import asyncio
import logging
from collections.abc import AsyncGenerator, Sequence
from contextlib import asynccontextmanager

from cara.integrations import Event, Worker
from cara.timeline import Timeline

from .errors import IntegrationError, integration_boundary

logger = logging.getLogger(__name__)


class WorkerSupervisor:
    def __init__(self, timeline: Timeline) -> None:
        self._timeline = timeline
        self._workers: dict[str, _WorkerRun] = {}

    def register(self, source: str, worker: Worker) -> None:
        key = f"{source}/{worker.name}"
        if key in self._workers:
            raise ValueError(f"Duplicate worker {key}")
        self._workers[key] = _WorkerRun(self._timeline, source, worker)

    def status(self) -> dict[str, str]:
        return {key: run.status for key, run in self._workers.items()}

    @asynccontextmanager
    async def running(self) -> AsyncGenerator[None]:
        tasks = [
            asyncio.create_task(run.start(), name=key)
            for key, run in self._workers.items()
        ]
        try:
            yield
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)


class _WorkerRun:
    def __init__(self, timeline: Timeline, source: str, worker: Worker) -> None:
        self._timeline = timeline
        self._source = source
        self._worker = worker
        self._cursor: str | None = None
        self._retry_delay = 1
        self._status = "starting"

    @property
    def status(self) -> str:
        return self._status

    @property
    def cursor(self) -> str | None:
        return self._cursor

    async def start(self) -> None:
        try:
            while True:
                try:
                    with integration_boundary():
                        self._cursor = await self._timeline.cursor(
                            self._source, self._worker.name
                        )
                        await self._worker.run(self)
                except IntegrationError as error:
                    problem = str(error)
                else:
                    problem = "unexpected exit"
                self._status = f"retrying after {problem}"
                logger.warning(
                    "Worker %s/%s %s in %ds",
                    self._source,
                    self._worker.name,
                    self._status,
                    self._retry_delay,
                )
                await asyncio.sleep(self._retry_delay)
                self._retry_delay = min(300, self._retry_delay * 2)
        finally:
            self._status = "stopped"

    async def append(
        self, events: Sequence[Event], *, cursor: str | None = None
    ) -> None:
        await self._timeline.append(
            self._source, self._worker.name, events, cursor=cursor
        )
        if cursor is not None:
            self._cursor = cursor
        self._status = "running"
        self._retry_delay = 1

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import timedelta

from cara.tasks import TaskWorker

from .models import TaskResult

_WRAP_UP_GRACE = timedelta(seconds=90)
_WRAP_UP = (
    "<deadline>Your time for this task is up. Do not start further work. Give "
    "your final answer now from what you have so far, and say what is still "
    "open.</deadline>"
)


class TaskDeadline:
    def __init__(self, time_limit: timedelta) -> None:
        self._time_limit = time_limit
        self._wrap_up_at = 0.0
        self._deadline_at = 0.0
        self._deadline: asyncio.Timeout | None = None
        self._resumed = asyncio.Event()
        self._resumed.set()

    async def run(self, worker: TaskWorker, prompt: str) -> TaskResult:
        loop = asyncio.get_running_loop()
        self._wrap_up_at = loop.time() + self._time_limit.total_seconds()
        self._deadline_at = self._wrap_up_at + _WRAP_UP_GRACE.total_seconds()
        wrap_up = asyncio.create_task(self._wrap_up(worker))
        try:
            async with asyncio.timeout_at(self._deadline_at) as deadline:
                self._deadline = deadline
                text = await worker.run(prompt)
            in_time = not wrap_up.done()
        finally:
            self._deadline = None
            wrap_up.cancel()
            await asyncio.gather(wrap_up, return_exceptions=True)
        return TaskResult(text, finished=in_time)

    @asynccontextmanager
    async def waiting(self) -> AsyncGenerator[None]:
        loop = asyncio.get_running_loop()
        paused_at = loop.time()
        self._resumed.clear()
        deadline = self._deadline
        if deadline is not None:
            deadline.reschedule(None)
        try:
            yield
        finally:
            paused = loop.time() - paused_at
            self._wrap_up_at += paused
            self._deadline_at += paused
            if deadline is not None:
                deadline.reschedule(self._deadline_at)
            self._resumed.set()

    async def _wrap_up(self, worker: TaskWorker) -> None:
        loop = asyncio.get_running_loop()
        while True:
            await self._resumed.wait()
            remaining = self._wrap_up_at - loop.time()
            if remaining <= 0:
                break
            await asyncio.sleep(remaining)
        await worker.steer(_WRAP_UP)

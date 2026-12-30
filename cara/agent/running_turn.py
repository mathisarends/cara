import asyncio
from collections.abc import AsyncGenerator
from contextlib import aclosing

from harnessed import Session
from harnessed.events.stream import StreamItem
from harnessed.models import UserMessage
from harnessed.runtime.handles import RunStream

from .runs import run_updates


class RunningTurn:
    def __init__(self, session: Session, prompt: UserMessage) -> None:
        self._session = session
        self._run: RunStream[None] | None = None
        self._admitted = asyncio.Event()
        self._events: asyncio.Queue[StreamItem[None]] = asyncio.Queue()
        self._failure: Exception | None = None
        self._observation = asyncio.create_task(self._observe(prompt))

    @property
    def ended(self) -> bool:
        return self._observation.done()

    async def admitted(self) -> None:
        await self._admitted.wait()
        if self._run is None and self._failure is not None:
            raise self._failure

    async def events(self) -> AsyncGenerator[StreamItem[None]]:
        while True:
            try:
                event = await self._events.get()
            except asyncio.QueueShutDown:
                break
            yield event
        if self._failure is not None:
            raise self._failure

    async def stop(self) -> None:
        try:
            await self._admitted.wait()
            if self._run is not None:
                await self._run.cancel()
        finally:
            self._observation.cancel()
            await asyncio.gather(self._observation, return_exceptions=True)

    async def _observe(self, prompt: UserMessage) -> None:
        try:
            async with self._session.stream(prompt) as run:
                self._run = run
                self._admitted.set()
                updates = run_updates(self._session, aiter(run))
                async with aclosing(updates) as stream:
                    async for event in stream:
                        self._events.put_nowait(event)
        except Exception as error:  # noqa: BLE001 - propagate run failures to listeners
            self._failure = error
        finally:
            self._admitted.set()
            self._events.shutdown()

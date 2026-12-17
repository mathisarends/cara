import asyncio
from collections.abc import AsyncGenerator
from contextlib import aclosing

from harnessed import Session
from harnessed.events import ModelRequestedEvent
from harnessed.events.stream import StreamItem
from harnessed.models import UserMessage
from harnessed.runtime.handles import RunStream

from .runs import run_updates, steer_running_turn


class RunningTurn:
    """One session run and its observation, which lasts as long as the run.

    The run is observed even while nobody listens, so its approvals stay
    answered and the session never drops a listener that fell behind.
    """

    def __init__(self, session: Session, prompt: UserMessage) -> None:
        self._session = session
        self._run: RunStream[None] | None = None
        self._admitted = asyncio.Event()
        self._events: asyncio.Queue[StreamItem[None]] = asyncio.Queue()
        self._failure: Exception | None = None
        self._hold: asyncio.Task[None] | None = None
        self._correction_id: str | None = None
        self._observation = asyncio.create_task(self._observe(prompt))

    @property
    def ended(self) -> bool:
        return self._observation.done()

    async def admitted(self) -> None:
        """Wait until the session accepted the prompt, raising what rejected it."""
        await self._admitted.wait()
        if self._run is None and self._failure is not None:
            raise self._failure

    async def events(self) -> AsyncGenerator[StreamItem[None]]:
        """Yield what the run did since it began or was last corrected."""
        queue = self._events
        while True:
            try:
                event = await queue.get()
            except asyncio.QueueShutDown:
                break
            yield event
        if self._failure is not None:
            raise self._failure

    def hold(self) -> None:
        """Ask the session to wait at its next step boundary."""
        if self.ended or self._hold is not None:
            return
        # Started eagerly, so the request is in line before a later resume.
        loop = asyncio.get_running_loop()
        self._hold = asyncio.eager_task_factory(loop, self._session.pause())

    async def steer(self, correction: UserMessage) -> bool:
        """Give the held run the correction; False when the run already ended."""
        await self._admitted.wait()
        run = self._run
        if run is None or run.done():
            return False
        correction_id = await steer_running_turn(self._session, run, correction)
        if correction_id is None:
            return False
        # Playback of the earlier steps was interrupted. Only the revised ones count.
        self._events = asyncio.Queue()
        self._correction_id = correction_id
        await self._release()
        return True

    async def stop(self) -> None:
        """Cancel the run and end its observation."""
        try:
            await self._admitted.wait()
            await self._release()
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
                        self._record(event)
        except Exception as error:  # noqa: BLE001 - propagate run failures to listeners
            self._failure = error
        finally:
            self._admitted.set()
            self._events.shutdown()

    def _record(self, event: StreamItem[None]) -> None:
        correction_id = self._correction_id
        if correction_id is not None:
            if not _requests_with(event, correction_id):
                return
            self._correction_id = None
        self._events.put_nowait(event)

    async def _release(self) -> None:
        hold = self._hold
        self._hold = None
        if hold is None:
            return
        try:
            await self._session.resume()
        finally:
            await asyncio.gather(hold, return_exceptions=True)


def _requests_with(event: StreamItem[None], message_id: str) -> bool:
    return isinstance(event, ModelRequestedEvent) and any(
        isinstance(message, UserMessage) and message.id == message_id
        for message in event.request.messages
    )

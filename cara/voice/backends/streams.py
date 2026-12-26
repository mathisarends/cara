import asyncio
from collections.abc import AsyncIterator

from .models import BackendAudio, BackendEvent, SessionClosed


class BackendStreams:
    def __init__(self, *, audio_capacity: int) -> None:
        self._events: asyncio.Queue[BackendEvent] = asyncio.Queue()
        self._audio: asyncio.Queue[BackendAudio] = asyncio.Queue(maxsize=audio_capacity)

    def close(self) -> None:
        self._audio.shutdown(immediate=True)
        closed = SessionClosed("closed")
        self.emit(closed)

    def emit(self, event: BackendEvent) -> None:
        self._events.put_nowait(event)

    async def send_audio(self, audio: BackendAudio) -> None:
        await self._audio.put(audio)

    async def events(self) -> AsyncIterator[BackendEvent]:
        while True:
            event = await self._events.get()
            yield event
            if isinstance(event, SessionClosed):
                return

    async def output_audio(self) -> AsyncIterator[BackendAudio]:
        while True:
            try:
                yield await self._audio.get()
            except asyncio.QueueShutDown:
                return

import asyncio
import logging
from collections.abc import AsyncGenerator, AsyncIterator, Callable
from contextlib import aclosing, asynccontextmanager
from typing import Protocol

from harnessed.kernel import Key

logger = logging.getLogger(__name__)


class Acknowledge(Protocol):
    async def __call__(
        self, transcript: str, *, steering: bool = False
    ) -> str | None: ...


ACKNOWLEDGE = Key[Acknowledge]("cara.voice.acknowledge")


@asynccontextmanager
async def acknowledged_phrases(
    answer: AsyncIterator[str],
    acknowledgement: asyncio.Task[str | None],
    spoken: Callable[[str], None],
) -> AsyncGenerator[AsyncIterator[str]]:
    """Keep consuming the accepted turn while feedback and its answer race.

    ``spoken`` learns the feedback when it goes ahead of the answer.
    """
    phrases: asyncio.Queue[str | None] = asyncio.Queue(maxsize=1)

    async def forward_answer() -> None:
        async for phrase in answer:
            await phrases.put(phrase)
        await phrases.put(None)

    async def read() -> AsyncGenerator[str]:
        first = tasks.create_task(phrases.get())
        await asyncio.wait(
            (first, acknowledgement), return_when=asyncio.FIRST_COMPLETED
        )
        if first.done():
            acknowledgement.cancel()
        else:
            try:
                feedback = acknowledgement.result()
            except Exception:
                logger.warning("Could not generate spoken feedback", exc_info=True)
            else:
                if feedback:
                    spoken(feedback)
                    yield feedback + " "
        phrase = await first
        while phrase is not None:
            yield phrase
            phrase = await phrases.get()

    async with asyncio.TaskGroup() as tasks:
        producer = tasks.create_task(forward_answer())
        try:
            async with aclosing(read()) as stream:
                yield stream
        finally:
            producer.cancel()

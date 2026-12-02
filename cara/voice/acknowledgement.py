import asyncio
import logging
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Coroutine
from contextlib import AbstractAsyncContextManager, aclosing, asynccontextmanager

from harnessed.kernel import Key

type Acknowledge = Callable[[str], Coroutine[None, None, str | None]]
ACKNOWLEDGE = Key[Acknowledge]("cara.voice.acknowledge")

logger = logging.getLogger(__name__)


@asynccontextmanager
async def acknowledged_phrases(
    answer: AbstractAsyncContextManager[AsyncIterator[str]],
    acknowledgement: asyncio.Task[str | None],
) -> AsyncGenerator[AsyncIterator[str]]:
    """Keep opening the conversation and running its tools while feedback plays."""
    phrases: asyncio.Queue[str | None] = asyncio.Queue(maxsize=1)

    async def forward_answer() -> None:
        async with answer as stream:
            async for phrase in stream:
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

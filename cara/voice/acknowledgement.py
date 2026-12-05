import asyncio
import logging
from collections.abc import AsyncGenerator, AsyncIterator, Callable
from contextlib import aclosing, asynccontextmanager
from enum import StrEnum
from typing import Protocol

from harnessed.kernel import Key

from cara.speech import PrerenderedPhrase

logger = logging.getLogger(__name__)


class Acknowledge(Protocol):
    async def __call__(
        self, transcript: str, *, steering: bool = False
    ) -> str | None:
        """What to say while Cara works on ``transcript``; None to say nothing.

        A ``PrerenderedPhrase`` plays its audio instead of being synthesized.
        """
        ...


ACKNOWLEDGE = Key[Acknowledge]("cara.voice.acknowledge")


class AcknowledgementOutcome(StrEnum):
    """What became of a turn's acknowledgement."""

    # Played ahead of the answer.
    SPOKEN = "spoken"
    # The acknowledgement model chose to say nothing.
    SILENT = "silent"
    # The answer began first, so it was dropped.
    LATE = "late"
    FAILED = "failed"


type AcknowledgementSettled = Callable[[AcknowledgementOutcome, str | None], None]


@asynccontextmanager
async def acknowledged_phrases(
    answer: AsyncIterator[str],
    acknowledgement: asyncio.Task[str | None],
    settled: AcknowledgementSettled,
) -> AsyncGenerator[AsyncIterator[str]]:
    """Keep consuming the accepted turn while feedback and its answer race.

    ``settled`` learns what became of the feedback, with its text when known.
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
            late = None
            if acknowledgement.done() and not acknowledgement.cancelled():
                late = acknowledgement.result()
            acknowledgement.cancel()
            settled(AcknowledgementOutcome.LATE, late)
        else:
            try:
                feedback = acknowledgement.result()
            except Exception:
                logger.warning("Could not generate spoken feedback", exc_info=True)
                settled(AcknowledgementOutcome.FAILED, None)
            else:
                if feedback:
                    settled(AcknowledgementOutcome.SPOKEN, feedback)
                    yield _before_answer(feedback)
                else:
                    settled(AcknowledgementOutcome.SILENT, None)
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


def _before_answer(feedback: str) -> str:
    """``feedback`` with the space that parts it from the answer, keeping its audio."""
    if isinstance(feedback, PrerenderedPhrase):
        return feedback.followed_by(" ")
    return feedback + " "

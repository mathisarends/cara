import asyncio
from collections.abc import AsyncGenerator, AsyncIterator, Callable

import pytest
from harnessed.kernel import Scope
from harnessed.models import ModelChunk, ModelRequest, TextPartRef, TextPurpose
from harnessed.testing import CallbackModel

from cara.extensions.acknowledgements import SpokenAcknowledgements
from cara.voice import ACKNOWLEDGE


@pytest.mark.parametrize(
    ("written", "spoken"),
    [
        ("Ich prüfe die Lampen.", "Ich prüfe die Lampen."),
        # Codex says the sentence as a preamble and again as its final answer.
        ("Ich prüfe die Lampen.Ich prüfe die Lampen.", "Ich prüfe die Lampen."),
        (
            "Ich mach das Licht aus. \nlierassistant<|fim_suffix|>\nIch mach das Licht aus.",
            "Ich mach das Licht aus.",
        ),
        ("Ich schau nach dem Regen in Köln.SKIP", "Ich schau nach dem Regen in Köln."),
        (
            # Luna can derail after a usable first sentence.
            "Ich mach das Licht im Flur aus. \n.scalablytyped\nSKIP\nI said use tools!",
            "Ich mach das Licht im Flur aus.",
        ),
        ("SKIP", None),
        ("Ich prüfe das. " * 20, None),
    ],
)
def test_the_acknowledgement_is_the_first_part_the_model_wrote(
    written: str, spoken: str | None
):
    async def write(request: ModelRequest) -> AsyncGenerator[ModelChunk]:
        yield ModelChunk(text=written)

    assert asyncio.run(_acknowledge(write)) == spoken


def test_the_acknowledgement_does_not_wait_for_what_follows_its_first_part():
    async def write(request: ModelRequest) -> AsyncGenerator[ModelChunk]:
        yield ModelChunk(text="Ich prüfe die Lampen.")
        yield ModelChunk(text="Ich")
        await asyncio.Event().wait()

    async def acknowledge_in_time() -> str | None:
        return await asyncio.wait_for(_acknowledge(write), timeout=5)

    assert asyncio.run(acknowledge_in_time()) == "Ich prüfe die Lampen."


def test_the_acknowledgement_stops_at_the_next_streamed_text_part():
    async def write(request: ModelRequest) -> AsyncGenerator[ModelChunk]:
        progress = TextPartRef(0, TextPurpose.PROGRESS)
        answer = TextPartRef(1, TextPurpose.ANSWER)
        yield ModelChunk(text="Ich prüfe ", text_part=progress)
        yield ModelChunk(text="die Lampen", text_part=progress)
        yield ModelChunk(text="ich prüfe die Lampen", text_part=answer)
        await asyncio.Event().wait()

    async def acknowledge_in_time() -> str | None:
        return await asyncio.wait_for(_acknowledge(write), timeout=5)

    assert asyncio.run(acknowledge_in_time()) == "Ich prüfe die Lampen"


async def _acknowledge(
    write: Callable[[ModelRequest], AsyncIterator[ModelChunk]],
) -> str | None:
    plugin = SpokenAcknowledgements(CallbackModel(write))
    async with Scope() as scope:
        await scope.install([plugin], strict=True)
        return await scope.get(ACKNOWLEDGE)("Welche Lampen sind an?")

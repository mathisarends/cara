import asyncio
from collections.abc import AsyncGenerator, AsyncIterator, Callable

import pytest
from harnessed.kernel import Scope
from harnessed.models import ModelChunk, ModelRequest, TextPartRef, TextPurpose
from harnessed.testing import CallbackModel

from cara.extensions.acknowledgements import SpokenAcknowledgements
from cara.llms import ServiceTier
from cara.voice import ACKNOWLEDGE


@pytest.mark.parametrize(
    ("written", "spoken"),
    [
        ("Ich prüfe die Lampen.", "Ich prüfe die Lampen."),
        (" Ich prüfe die Lampen. \n", "Ich prüfe die Lampen."),
        ("Ich prüfe die Lampen", "Ich prüfe die Lampen"),
        ("SKIP", None),
        ("SKIP.", None),
    ],
)
def test_the_acknowledgement_is_the_sentence_the_model_wrote(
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


@pytest.mark.parametrize("service_tier", [None, "fast"])
def test_the_acknowledgement_is_requested_at_its_service_tier(
    service_tier: ServiceTier | None,
):
    requests: list[ModelRequest] = []

    async def write(request: ModelRequest) -> AsyncGenerator[ModelChunk]:
        requests.append(request)
        yield ModelChunk(text="Ich prüfe die Lampen.")

    asyncio.run(_acknowledge(write, service_tier=service_tier))

    provider_options = requests[0].settings.provider_options
    assert provider_options.get("openai_service_tier") == service_tier


async def _acknowledge(
    write: Callable[[ModelRequest], AsyncIterator[ModelChunk]],
    *,
    service_tier: ServiceTier | None = None,
) -> str | None:
    plugin = SpokenAcknowledgements(CallbackModel(write), service_tier=service_tier)
    async with Scope() as scope:
        await scope.install([plugin], strict=True)
        return await scope[ACKNOWLEDGE]("Welche Lampen sind an?")

import asyncio
from collections.abc import AsyncGenerator

import pytest
from harnessed.kernel import Scope
from harnessed.models import ModelChunk, ModelRequest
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
        ("SKIP", None),
        ("Ich prüfe das. " * 20, None),
    ],
)
def test_the_acknowledgement_is_the_final_sentence_the_model_wrote(
    written: str, spoken: str | None
):
    async def write(request: ModelRequest) -> AsyncGenerator[ModelChunk]:
        yield ModelChunk(text=written)

    async def acknowledge() -> str | None:
        plugin = SpokenAcknowledgements(CallbackModel(write))
        async with Scope() as scope:
            await scope.install([plugin], strict=True)
            return await scope.get(ACKNOWLEDGE)("Welche Lampen sind an?")

    assert asyncio.run(acknowledge()) == spoken

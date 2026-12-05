import asyncio

from cara.voice.activation import (
    Activation,
    ExternalActivationSource,
    ListenActivation,
)


def test_queues_manual_activation() -> None:
    async def run() -> Activation:
        source = ExternalActivationSource()
        await source.activate(speech_start_timeout_seconds=4.0)

        activations = source.activations()
        return await anext(activations)

    assert asyncio.run(run()) == ListenActivation(
        sequence=None,
        speech_start_timeout_seconds=4.0,
    )

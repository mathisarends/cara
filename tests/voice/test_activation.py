from cara.voice.activation import (
    ExternalActivationSource,
    ListenActivation,
)


async def test_queues_manual_activation() -> None:
    source = ExternalActivationSource()
    await source.activate(speech_start_timeout_seconds=4.0)

    activations = source.activations()
    activation = await anext(activations)

    assert activation == ListenActivation(
        sequence=None,
        speech_start_timeout_seconds=4.0,
    )

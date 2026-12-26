from collections.abc import AsyncIterator
from typing import cast

from cara.extensions.wake_word.activation import WakeWordActivationSource
from cara.extensions.wake_word.listener import WakeWordListener
from cara.voice import (
    ActivationKind,
    ListenActivation,
    WakeWordDetection,
)

_DETECTIONS = (
    WakeWordDetection(sequence=1, score=0.9, name="hey_mycroft"),
    WakeWordDetection(sequence=2, score=0.8, name="hey_mycroft"),
)


class _WakeWords:
    async def detections(self) -> AsyncIterator[WakeWordDetection]:
        for detection in _DETECTIONS:
            yield detection


async def test_activates_on_every_detection() -> None:
    source = WakeWordActivationSource(cast(WakeWordListener, _WakeWords()))

    activations = [activation async for activation in source.activations()]

    assert activations == [
        ListenActivation(
            sequence=detection.sequence,
            kind=ActivationKind.WAKE_WORD,
            detection=detection,
        )
        for detection in _DETECTIONS
    ]

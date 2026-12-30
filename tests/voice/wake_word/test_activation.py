from collections.abc import AsyncIterator
from typing import cast

from cara.voice import (
    ActivationKind,
    ListenActivation,
    WakeWordDetection,
)
from cara.voice.wake_word.activation import WakeWordActivationSource
from cara.voice.wake_word.listener import WakeWordListener
from cara.voice.wake_word.nearest import NearestMicrophone

_DETECTIONS = (
    WakeWordDetection(sequence=1, score=0.9, name="hey_mycroft"),
    WakeWordDetection(sequence=2, score=0.8, name="hey_mycroft"),
)


class _WakeWords:
    async def detections(self) -> AsyncIterator[WakeWordDetection]:
        for detection in _DETECTIONS:
            yield detection


async def test_activates_on_every_detection() -> None:
    source = WakeWordActivationSource(
        cast(WakeWordListener, _WakeWords()),
        "desk",
        NearestMicrophone({"desk": lambda: 0.0}),
    )

    activations = [activation async for activation in source.activations()]

    assert activations == [
        ListenActivation(
            sequence=detection.sequence,
            kind=ActivationKind.WAKE_WORD,
            detection=detection,
            microphone="desk",
        )
        for detection in _DETECTIONS
    ]

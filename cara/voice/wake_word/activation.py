import logging
from collections.abc import AsyncIterator

from cara.voice import (
    Activation,
    ActivationKind,
    ActivationSource,
    ListenActivation,
)

from .listener import WakeWordListener
from .nearest import NearestMicrophone

logger = logging.getLogger(__name__)


class WakeWordActivationSource(ActivationSource):
    def __init__(
        self,
        listener: WakeWordListener,
        microphone: str,
        nearest_microphone: NearestMicrophone,
    ) -> None:
        self._listener = listener
        self._microphone = microphone
        self._nearest_microphone = nearest_microphone

    async def activations(self) -> AsyncIterator[Activation]:
        async for detection in self._listener.detections():
            logger.info(
                "Wake word %r detected by %s (score=%.2f, sequence=%d)",
                detection.name,
                self._microphone,
                detection.score,
                detection.sequence,
            )
            nearest = await self._nearest_microphone.is_nearest(self._microphone)
            yield ListenActivation(
                sequence=detection.sequence,
                kind=ActivationKind.WAKE_WORD,
                detection=detection,
                microphone=self._microphone,
                nearest=nearest,
            )

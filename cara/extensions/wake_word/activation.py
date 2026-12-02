import logging
from collections.abc import AsyncIterator

from cara.extensions.wake_word.listener import WakeWordListener
from cara.voice.activation import (
    Activation,
    ActivationKind,
    ActivationSource,
    ListenActivation,
)

logger = logging.getLogger(__name__)


class WakeWordActivationSource(ActivationSource):
    """Activates on every wake word detection."""

    def __init__(
        self, listener: WakeWordListener, microphone: str | None = None
    ) -> None:
        self._listener = listener
        self._microphone = microphone

    async def activations(self) -> AsyncIterator[Activation]:
        async for detection in self._listener.detections():
            logger.info(
                "Wake word %r detected (score=%.2f, sequence=%d)",
                detection.name,
                detection.score,
                detection.sequence,
            )
            yield ListenActivation(
                sequence=detection.sequence,
                kind=ActivationKind.WAKE_WORD,
                detection=detection,
                microphone=self._microphone,
            )

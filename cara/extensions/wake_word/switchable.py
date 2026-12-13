import asyncio
import logging

from wakewordkit import WakeWordDetector

from .models import WakeWordSettings

logger = logging.getLogger(__name__)


class SwitchableWakeWord:
    """The wake word settings every microphone listens with, changeable live.

    Listeners read ``settings`` for each audio frame, so a change applies from
    the next frame on, also in the middle of a conversation.
    """

    def __init__(self, settings: WakeWordSettings) -> None:
        self._settings = settings

    @property
    def settings(self) -> WakeWordSettings:
        return self._settings

    async def apply(self, settings: WakeWordSettings) -> None:
        """Listen with ``settings`` from the next audio frame on.

        The model loads first, so one that cannot load raises and leaves the
        current settings in place.
        """
        if settings == self._settings:
            return
        await asyncio.to_thread(create_detector, settings)
        self._settings = settings
        logger.info('Listening for "%s" from now on', settings.wake_word.phrase)


def create_detector(settings: WakeWordSettings) -> WakeWordDetector:
    """A detector for the configured wake word; loading its model takes a moment."""
    return WakeWordDetector(
        settings.wake_word.model,
        threshold=settings.sensitivity,
        cooldown=settings.cooldown,
    )

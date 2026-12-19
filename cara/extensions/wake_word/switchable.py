import asyncio
import logging

from wakewordkit import WakeWordDetector

from .models import WakeWordSettings

logger = logging.getLogger(__name__)


class SwitchableWakeWord:
    def __init__(self, settings: WakeWordSettings) -> None:
        self._settings = settings

    @property
    def settings(self) -> WakeWordSettings:
        return self._settings

    async def apply(self, settings: WakeWordSettings) -> None:
        if settings == self._settings:
            return
        await asyncio.to_thread(create_detector, settings)
        self._settings = settings
        logger.info('Listening for "%s" from now on', settings.wake_word.phrase)


def create_detector(settings: WakeWordSettings) -> WakeWordDetector:
    return WakeWordDetector(
        settings.wake_word.model,
        threshold=settings.sensitivity,
        cooldown=settings.cooldown,
    )

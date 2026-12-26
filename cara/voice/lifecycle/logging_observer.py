import logging
from collections.abc import Callable

from .events import (
    SessionStarted,
    UserSpeechEnded,
    VoiceConversationEnded,
    VoiceLifecycleEvent,
)
from .observer import VoiceLifecycleObserver

logger = logging.getLogger(__name__)


class LoggingObserver(VoiceLifecycleObserver):
    def __init__(self, *, wake_word_phrase: Callable[[], str]) -> None:
        self._wake_word_phrase = wake_word_phrase

    async def on_lifecycle_event(self, event: VoiceLifecycleEvent) -> None:
        match event:
            case SessionStarted() | VoiceConversationEnded():
                phrase = self._wake_word_phrase()
                logger.info('Listening for "%s". Press Ctrl+C to quit.', phrase.title())
            case UserSpeechEnded(speaker=speaker) if speaker is not None:
                logger.info(
                    "Speaker for turn %s: %s", event.turn_id, speaker.name or "unknown"
                )

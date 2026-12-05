import logging
from collections.abc import Callable

from .events import (
    SessionStarted,
    VoiceConversationEnded,
    VoiceLifecycleEvent,
)
from .observer import VoiceLifecycleObserver

logger = logging.getLogger(__name__)


class LoggingObserver(VoiceLifecycleObserver):
    """Logs user-facing voice-session status changes."""

    def __init__(self, *, wake_word_phrase: Callable[[], str]) -> None:
        # Asked on every event, since the wake word can change while Cara runs.
        self._wake_word_phrase = wake_word_phrase

    async def on_lifecycle_event(self, event: VoiceLifecycleEvent) -> None:
        match event:
            case SessionStarted() | VoiceConversationEnded():
                phrase = self._wake_word_phrase()
                logger.info(
                    'Listening for "%s". Press Ctrl+C to quit.', phrase.title()
                )

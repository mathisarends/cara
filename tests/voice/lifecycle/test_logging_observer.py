import asyncio
import logging

from cara.core.voice.lifecycle import (
    SessionStarted,
    VoiceConversationEnded,
)
from cara.core.voice.lifecycle.logging_observer import LoggingObserver

_LOGGER = "cara.core.voice.lifecycle.logging_observer"


def test_session_start_logs_configured_wake_word(caplog) -> None:
    async def run() -> None:
        observer = LoggingObserver(wake_word_phrase="hey jarvis")
        await observer.on_lifecycle_event(SessionStarted())

    with caplog.at_level(logging.INFO, logger=_LOGGER):
        asyncio.run(run())

    assert 'Listening for "Hey Jarvis". Press Ctrl+C to quit.' in caplog.messages


def test_wake_word_readiness_is_logged_after_conversation_ends(caplog) -> None:
    async def run() -> None:
        observer = LoggingObserver(wake_word_phrase="hey mycroft")
        await observer.on_lifecycle_event(
            VoiceConversationEnded(reason="inactivity_timeout")
        )

    with caplog.at_level(logging.INFO, logger=_LOGGER):
        asyncio.run(run())

    assert caplog.messages == ['Listening for "Hey Mycroft". Press Ctrl+C to quit.']

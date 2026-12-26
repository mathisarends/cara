import logging

from cara.voice.lifecycle import (
    LoggingObserver,
    SessionStarted,
    VoiceConversationEnded,
)

_LOGGER = "cara.voice.lifecycle.logging_observer"


async def test_session_start_logs_configured_wake_word(caplog) -> None:
    observer = LoggingObserver(wake_word_phrase=lambda: "hey jarvis")

    with caplog.at_level(logging.INFO, logger=_LOGGER):
        await observer.on_lifecycle_event(SessionStarted())

    assert 'Listening for "Hey Jarvis". Press Ctrl+C to quit.' in caplog.messages


async def test_wake_word_readiness_is_logged_after_conversation_ends(caplog) -> None:
    observer = LoggingObserver(wake_word_phrase=lambda: "hey mycroft")

    with caplog.at_level(logging.INFO, logger=_LOGGER):
        await observer.on_lifecycle_event(
            VoiceConversationEnded(reason="inactivity_timeout")
        )

    assert caplog.messages == ['Listening for "Hey Mycroft". Press Ctrl+C to quit.']

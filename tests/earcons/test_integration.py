import asyncio
from uuid import UUID

from harnessed.kernel import Scope

from cara.audio import AudioPlayback
from cara.extensions.earcons.plugin import (
    DEFAULT_SOUNDS_DIR,
    Earcon,
    Earcons,
)
from cara.voice.lifecycle import (
    AssistantTurnStarted,
    VoiceConversationEnded,
    VoiceLifecycleEvent,
    WakeWordDetected,
)
from cara.voice.lifecycle.events import SessionStopped, VoiceOpening


class _RecordingPlayback(AudioPlayback):
    def __init__(self) -> None:
        self.audio: list[bytes] = []

    async def play(self, audio: bytes) -> None:
        self.audio.append(audio)


def _played(event: VoiceLifecycleEvent) -> list[bytes]:
    async def run() -> list[bytes]:
        playback = _RecordingPlayback()
        async with Scope() as scope:
            earcons = Earcons()
            await scope.plugin(earcons)
            opening = VoiceOpening(playback)
            await scope.dispatch(opening)
            await scope.dispatch(event)
        return playback.audio

    return asyncio.run(run())


def _earcon(earcon: Earcon) -> bytes:
    return (DEFAULT_SOUNDS_DIR / f"{earcon}.wav").read_bytes()


def test_wake_word_detected_plays_the_wake_earcon() -> None:
    event = WakeWordDetected(score=0.8, sequence=4, name="hey_mycroft")

    assert _played(event) == [_earcon(Earcon.WAKE)]


def test_conversation_timeout_is_silent() -> None:
    event = VoiceConversationEnded(reason="inactivity")

    assert _played(event) == []


def test_assistant_turn_starts_silently() -> None:
    assert _played(AssistantTurnStarted(turn_id=UUID(int=10))) == []


def test_session_stops_silently() -> None:
    assert _played(SessionStopped()) == []

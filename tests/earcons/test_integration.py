import asyncio
from pathlib import Path
from uuid import UUID

from harnessed.kernel import Scope

from cara.audio import AudioPlayback
from cara.extensions.earcons import Earcon, Earcons
from cara.extensions.earcons.plugin import DEFAULT_SOUNDS_DIR
from cara.voice.lifecycle import (
    AssistantTurnStarted,
    SessionStopped,
    VoiceConversationEnded,
    VoiceLifecycleEvent,
    VoiceOpening,
    WakeWordDetected,
)


class _RecordingPlayback(AudioPlayback):
    def __init__(self) -> None:
        self.audio: list[bytes] = []

    async def play(self, audio: bytes) -> None:
        self.audio.append(audio)


def _played(
    event: VoiceLifecycleEvent, *, sounds_dir: Path | None = None
) -> list[bytes]:
    async def run() -> list[bytes]:
        playback = _RecordingPlayback()
        async with Scope() as scope:
            earcons = Earcons(sounds_dir=sounds_dir)
            await scope.plugin(earcons)
            opening = VoiceOpening(playback)
            await scope.dispatch(opening)
            await scope.dispatch(event)
        return playback.audio

    return asyncio.run(run())


def _earcon(earcon: Earcon) -> bytes:
    return (DEFAULT_SOUNDS_DIR / f"{earcon}.wav").read_bytes()


def test_wake_word_plays_bundled_cue_without_a_personal_recording(
    tmp_path: Path,
) -> None:
    event = WakeWordDetected(score=0.8, sequence=4, name="hey_mycroft")

    assert _played(event, sounds_dir=tmp_path) == [_earcon(Earcon.WAKE)]


def test_conversation_timeout_is_silent() -> None:
    event = VoiceConversationEnded(reason="inactivity")

    assert _played(event) == []


def test_assistant_turn_starts_silently() -> None:
    assert _played(AssistantTurnStarted(turn_id=UUID(int=10))) == []


def test_session_stops_silently() -> None:
    assert _played(SessionStopped()) == []

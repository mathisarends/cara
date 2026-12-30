from pathlib import Path
from uuid import UUID

import pytest
from harnessed.kernel import Scope

from cara.audio import AudioPlayback
from cara.voice.earcons import Earcon, Earcons, TimeoutSound
from cara.voice.earcons.plugin import DEFAULT_SOUNDS_DIR
from cara.voice.lifecycle import (
    AssistantTurnStarted,
    ListeningTimeoutWarning,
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


async def _played(
    event: VoiceLifecycleEvent,
    *,
    sounds_dir: Path | None = None,
    timeout_sound: TimeoutSound | None = TimeoutSound.KIESEL_FEIN,
) -> list[bytes]:
    playback = _RecordingPlayback()
    async with Scope() as scope:
        earcons = Earcons(sounds_dir=sounds_dir, timeout_sound=timeout_sound)
        await scope.plugin(earcons)
        opening = VoiceOpening(playback)
        await scope.dispatch(opening)
        await scope.dispatch(event)
    return playback.audio


def _earcon(earcon: Earcon | TimeoutSound) -> bytes:
    return (DEFAULT_SOUNDS_DIR / f"{earcon}.wav").read_bytes()


async def test_wake_word_plays_bundled_cue_without_a_personal_recording(
    tmp_path: Path,
) -> None:
    event = WakeWordDetected(score=0.8, sequence=4, name="hey_mycroft")

    assert await _played(event, sounds_dir=tmp_path) == [_earcon(Earcon.WAKE)]


@pytest.mark.parametrize("sound", [*TimeoutSound, None])
async def test_timeout_warning_plays_only_the_selected_sound(
    sound: TimeoutSound | None,
) -> None:
    event = ListeningTimeoutWarning(UUID(int=1), 8)

    expected = [_earcon(sound)] if sound is not None else []
    assert await _played(event, timeout_sound=sound) == expected


async def test_conversation_timeout_is_silent() -> None:
    event = VoiceConversationEnded(reason="inactivity")

    assert await _played(event) == []


async def test_assistant_turn_starts_silently() -> None:
    assert await _played(AssistantTurnStarted(turn_id=UUID(int=10))) == []


async def test_session_stops_silently() -> None:
    assert await _played(SessionStopped()) == []

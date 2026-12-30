import wave
from pathlib import Path
from uuid import UUID

import pytest
from harnessed.kernel import Scope

from cara.audio import AudioPlayback
from cara.voice.earcons import Earcon, Earcons, TimeoutSound
from cara.voice.earcons.plugin import DEFAULT_SOUNDS_DIR
from cara.voice.lifecycle import ListeningTimeoutWarning, VoiceOpening, WakeWordDetected


class _RecordingAudioPlayer(AudioPlayback):
    def __init__(self) -> None:
        self.audio: list[bytes] = []

    async def play(self, audio: bytes) -> None:
        self.audio.append(audio)


@pytest.mark.parametrize("earcon", [*Earcon, *TimeoutSound])
def test_earcon_asset_is_16_bit_pcm_wav(earcon: Earcon | TimeoutSound) -> None:
    path = DEFAULT_SOUNDS_DIR / f"{earcon}.wav"

    assert path.is_file()
    with wave.open(str(path)) as audio:
        assert audio.getsampwidth() == 2


async def test_player_warms_cache_and_play_uses_cached_wav_bytes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    sounds = {earcon: str(earcon).encode() for earcon in [*Earcon, *TimeoutSound]}
    for earcon, audio in sounds.items():
        (tmp_path / f"{earcon}.wav").write_bytes(audio)

    reads = 0
    original_read_bytes = Path.read_bytes

    def count_read_bytes(candidate: Path) -> bytes:
        nonlocal reads
        reads += 1
        return original_read_bytes(candidate)

    monkeypatch.setattr(Path, "read_bytes", count_read_bytes)

    audio_player = _RecordingAudioPlayer()
    integration = Earcons(sounds_dir=tmp_path)
    assert reads == 0
    async with Scope() as scope:
        await scope.plugin(integration)
        opening = VoiceOpening(audio_player)
        await scope.dispatch(opening)
        assert reads == 2
        wake = WakeWordDetected("hey_mycroft", 0.9, 1)
        await scope.dispatch(wake)
        await scope.dispatch(wake)
        warning = ListeningTimeoutWarning(UUID(int=1), 8)
        await scope.dispatch(warning)
    requested = audio_player.audio

    assert requested == [
        sounds[Earcon.WAKE],
        sounds[Earcon.WAKE],
        sounds[TimeoutSound.KIESEL_FEIN],
    ]
    assert reads == 2

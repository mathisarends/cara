import asyncio
import io
import wave
from pathlib import Path

from harnessed.kernel import Scope

from cara.audio import AudioFormat
from cara.audio.playback import PlaybackController
from cara.audio.ports import AudioOutput
from cara.echo_cancellation import PlaybackReference, ReferenceTapOutput
from cara.lifecycle import WakeWordDetected
from cara.lifecycle.events import VoiceOpening
from cara.plugins.earcons import Earcon, Earcons

_SAMPLE_RATE = 16_000
_FRAMES = 160


class RecordingOutput(AudioOutput):
    def __init__(self) -> None:
        self.chunks: list[bytes] = []

    @property
    def is_playing(self) -> bool:
        return False

    async def start(self, *, sample_rate: int, channels: int) -> None:
        assert sample_rate == 44_100
        assert channels == 2

    async def stop(self) -> None:
        pass

    async def play_chunk(self, chunk: bytes) -> None:
        self.chunks.append(chunk)

    async def clear_buffer(self) -> None:
        pass


def _wav() -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as audio:
        audio.setnchannels(2)
        audio.setsampwidth(2)
        audio.setframerate(44_100)
        audio.writeframes((1000).to_bytes(2, "little", signed=True) * 2 * 441)
    return buffer.getvalue()


def test_earcon_playback_is_available_as_mono_microphone_reference(
    tmp_path: Path,
) -> None:
    for earcon in Earcon:
        (tmp_path / f"{earcon}.wav").write_bytes(_wav())

    reference = PlaybackReference(_SAMPLE_RATE)
    playback = PlaybackController(
        ReferenceTapOutput(RecordingOutput(), reference),
        audio_format=AudioFormat(sample_rate=24_000),
        notify=lambda _: None,
    )

    async def run() -> None:
        async with Scope() as scope:
            earcons = Earcons(sounds_dir=tmp_path)
            await scope.plugin(earcons)
            opening = VoiceOpening(playback)
            await scope.dispatch(opening)
            detected = WakeWordDetected(score=0.9, sequence=1, name="hey_mycroft")
            await scope.dispatch(detected)
        await playback.stop()

    asyncio.run(run())

    assert reference.read(0, _FRAMES) == (
        (1000).to_bytes(2, "little", signed=True) * _FRAMES
    )

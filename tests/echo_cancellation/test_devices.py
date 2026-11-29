import asyncio
import io
import wave
from pathlib import Path

from doubles import FakeAudioDevices
from harnessed.kernel import Scope

from cara.audio import AudioFormat
from cara.audio.plugin import BufferedAudio, Devices
from cara.audio.ports import AudioOutput
from cara.earcons import Earcon, Earcons
from cara.echo_cancellation import (
    EchoCancellation,
    EchoCancellationSettings,
    PlaybackReference,
    ReferenceTapOutput,
)
from cara.voice.lifecycle import WakeWordDetected
from cara.voice.lifecycle.events import VoiceOpening
from cara.voice.playback import PlaybackController

_SAMPLE_RATE = 16_000
_FRAMES = 160


def test_buffered_audio_uses_the_echo_cancellation_plugin_when_installed() -> None:
    async def run() -> None:
        hardware = FakeAudioDevices()
        devices = Devices(hardware)
        buffered = BufferedAudio()
        settings = EchoCancellationSettings()
        cancellation = EchoCancellation(settings)

        async with Scope() as scope:
            await scope.install([devices, buffered], strict=True)
            assert scope.get(AudioOutput) is hardware.output

        async with Scope() as scope:
            await scope.install([devices, buffered, cancellation], strict=True)
            assert isinstance(scope.get(AudioOutput), ReferenceTapOutput)

    asyncio.run(run())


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

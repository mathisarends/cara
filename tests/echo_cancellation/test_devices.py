import asyncio
import io
import wave
from contextlib import AsyncExitStack
from pathlib import Path

import numpy as np
from doubles import FakeAudioDevices, RecordingAudioOutput, StreamingAudioInput
from harnessed.kernel import Scope

from cara.audio import (
    AudioFormat,
    AudioInput,
    AudioInputFactory,
    AudioOutput,
    AudioOutputFactory,
    AudioOutputSettings,
    BufferedAudio,
    Devices,
    EchoPresence,
    SwitchableOutput,
    SwitchableOutputDevices,
)
from cara.extensions.earcons import Earcon, Earcons
from cara.extensions.echo_cancellation import (
    EchoCancellation,
    EchoCancellationSettings,
    PlaybackReference,
    ReferenceTapOutput,
)
from cara.extensions.echo_cancellation import devices as echo_devices
from cara.voice.lifecycle import VoiceOpening, WakeWordDetected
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


class _CleanedWhereCaptured(StreamingAudioInput, EchoPresence):
    """A microphone that cancels the echo of the speaker next to it itself."""

    @property
    def echo_confidence(self) -> float:
        return 0.0


class _Microphone(AudioInputFactory):
    def __init__(self, audio_input: AudioInput) -> None:
        self._audio_input = audio_input

    async def open(self, resources: AsyncExitStack) -> AudioInput:
        return self._audio_input


class _Speaker(AudioOutputFactory):
    @property
    def settings(self) -> AudioOutputSettings:
        return AudioOutputSettings(name="desk")

    async def open(self, resources: AsyncExitStack) -> AudioOutput:
        return RecordingAudioOutput()


def test_only_microphones_that_did_not_cancel_their_own_echo_are_filtered() -> None:
    plain = StreamingAudioInput()
    cleaned = _CleanedWhereCaptured()
    microphones = {"desk": _Microphone(plain), "node": _Microphone(cleaned)}
    switchable_output = SwitchableOutput([_Speaker()], "desk")
    device_factory = SwitchableOutputDevices(microphones, switchable_output)
    cancellation = EchoCancellation(EchoCancellationSettings())

    async def run() -> None:
        async with AsyncExitStack() as resources:
            opened = await device_factory.open(resources)

            devices = cancellation(opened)

            assert devices.input is not plain
            assert devices.echo_presence is devices.input
            (node,) = devices.additional_microphones
            assert node.input is cleaned
            assert node.echo_presence is cleaned

    asyncio.run(run())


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
    output = RecordingAudioOutput()
    tap = ReferenceTapOutput(output, reference)
    playback = PlaybackController(
        tap,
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

    assert set(output.start_formats) == {(44_100, 2)}
    assert reference.read(0, _FRAMES) == (
        (1000).to_bytes(2, "little", signed=True) * _FRAMES
    )


def test_fractional_rate_reference_is_independent_of_stereo_chunk_boundaries() -> None:
    rng = np.random.default_rng(101)
    stereo = rng.integers(-16384, 16384, (44100, 2), dtype="<i2")

    async def render(chunk_frames: int) -> bytes:
        reference = PlaybackReference(_SAMPLE_RATE)
        output = RecordingAudioOutput()
        tap = ReferenceTapOutput(output, reference)
        await tap.start(sample_rate=44_100, channels=2)
        for start in range(0, len(stereo), chunk_frames):
            await tap.play_chunk(stereo[start : start + chunk_frames].tobytes())
        assert b"".join(output.chunks) == stereo.tobytes()
        return reference.snapshot().pcm

    whole = asyncio.run(render(len(stereo)))
    assert len(whole) == 2 * _SAMPLE_RATE
    assert asyncio.run(render(67)) == whole


def test_large_tts_burst_keeps_audible_samples_in_history(monkeypatch, clock) -> None:
    reference = PlaybackReference(_SAMPLE_RATE, history_seconds=2)
    output = RecordingAudioOutput()
    tap = ReferenceTapOutput(output, reference)
    data = np.random.default_rng(13).integers(
        -16384, 16384, 6 * _SAMPLE_RATE, dtype="<i2"
    )
    checked = []

    async def advance(seconds: float) -> None:
        clock.now += seconds
        # A listener hears the stream 750 ms after the acoustic clock started.
        index = int((clock.now - 0.75) * _SAMPLE_RATE)
        if index >= 0:
            assert reference.read(index, 160) == data[index : index + 160].tobytes()
            checked.append(index)

    monkeypatch.setattr(echo_devices, "monotonic", clock)
    monkeypatch.setattr(echo_devices, "sleep", advance)

    async def run() -> None:
        await tap.start(sample_rate=_SAMPLE_RATE, channels=1)
        await tap.play_chunk(data.tobytes())

    asyncio.run(run())
    assert checked and checked[-1] >= 4 * _SAMPLE_RATE
    assert b"".join(output.chunks) == data.tobytes()


def test_interrupted_burst_does_not_resume_after_clear(monkeypatch) -> None:
    reference = PlaybackReference(_SAMPLE_RATE, history_seconds=1)
    output = RecordingAudioOutput()
    tap = ReferenceTapOutput(output, reference)

    async def interrupt(_: float) -> None:
        await tap.clear_buffer()

    monkeypatch.setattr(echo_devices, "sleep", interrupt)

    async def run() -> None:
        await tap.start(sample_rate=_SAMPLE_RATE, channels=1)
        await tap.play_chunk(bytes(4 * _SAMPLE_RATE))

    asyncio.run(run())
    assert len(b"".join(output.chunks)) == _SAMPLE_RATE

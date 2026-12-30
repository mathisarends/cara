import struct
from typing import cast

import pytest

import cara.audio.local.portaudio as portaudio_module
from cara.audio.local import LocalOutputSettings, LocalSpeaker
from cara.audio.local.hardware import Hardware, HardwareTracker
from cara.audio.local.portaudio import PortAudio


class _OutputStream:
    def __init__(self) -> None:
        self.writes: list[bytes] = []
        self.stopped = False
        self.closed = False

    def write(self, audio: bytes) -> None:
        self.writes.append(audio)

    def stop_stream(self) -> None:
        self.stopped = True

    def close(self) -> None:
        self.closed = True


class _PyAudio:
    def __init__(self) -> None:
        self.stream = _OutputStream()
        self.opened_with: dict[str, object] | None = None
        self.terminated = False

    def open(self, **options: object) -> _OutputStream:
        self.opened_with = options
        return self.stream

    def terminate(self) -> None:
        self.terminated = True


async def test_local_speaker_plays_volume_adjusted_pcm_and_releases_the_device(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend = _PyAudio()
    monkeypatch.setattr(portaudio_module.pyaudio, "PyAudio", lambda: backend)

    settings = LocalOutputSettings(device_index=4)
    async with LocalSpeaker(settings, trailing_silence_seconds=0) as speaker:
        await speaker.set_volume(50)
        await speaker.start(sample_rate=16_000, channels=1)
        await speaker.play_chunk(struct.pack("<2h", 100, -100))
        await speaker.stop()
        assert not backend.terminated

    assert backend.stream.writes == [struct.pack("<2h", 50, -50)]
    assert backend.stream.stopped
    assert backend.stream.closed
    assert backend.terminated


class _WindowsDefault(Hardware):
    def __init__(self) -> None:
        self.current = "monitor"

    def device_id(self) -> str:
        return self.current

    def device_name(self) -> str:
        return self.current


class _Session:
    def __init__(self) -> None:
        self.opened: list[_OutputStream] = []

    def open_stream(self, *_selection: object, **_options: object) -> _OutputStream:
        stream = _OutputStream()
        self.opened.append(stream)
        return stream

    def close(self) -> None:
        pass


@pytest.mark.parametrize("check_interval_seconds", [0, 60])
async def test_speech_moves_to_the_headphones_the_user_puts_on(
    check_interval_seconds: float,
) -> None:
    default = _WindowsDefault()
    session = _Session()
    speaker = LocalSpeaker(
        LocalOutputSettings(),
        trailing_silence_seconds=0,
        port_audio=cast(PortAudio, session),
        hardware_tracker=HardwareTracker(
            default, check_interval_seconds=check_interval_seconds
        ),
    )
    async with speaker:
        await speaker.start(sample_rate=16_000, channels=1)
        await speaker.play_chunk(b"\x01\x00")
        default.current = "headphones"
        if check_interval_seconds:
            await speaker.start(sample_rate=16_000, channels=1)
        await speaker.play_chunk(b"\x02\x00")

    monitor, headphones = session.opened
    assert (monitor.writes, headphones.writes) == ([b"\x01\x00"], [b"\x02\x00"])
    assert monitor.closed

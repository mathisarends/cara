from collections.abc import Callable
from typing import Protocol, cast
from unittest.mock import Mock

import pytest

from cara.audio.local import LocalMicrophone
from cara.audio.local.hardware import Hardware, HardwareTracker
from cara.audio.local.portaudio import PortAudio, pyaudio


class _Stream(Protocol):
    stop_stream: Mock
    close: Mock


class _Session(Protocol):
    streams: list[object]
    open_calls: list[dict[str, object]]
    closed: bool


@pytest.mark.parametrize(
    ("create", "message"),
    [
        (lambda: LocalMicrophone(sample_rate=0), "sample_rate must be positive"),
        (lambda: LocalMicrophone(channels=0), "channels must be positive"),
        (
            lambda: LocalMicrophone(frames_per_chunk=0),
            "frames_per_chunk must be positive",
        ),
    ],
)
def test_rejects_invalid_audio_format(
    create: Callable[[], LocalMicrophone], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        create()


@pytest.mark.parametrize("device_index", [None, 3])
async def test_starts_streams_and_stops_releasing_port_audio(
    audio_session: _Session,
    stream_factory: Callable[..., _Stream],
    device_index: int | None,
) -> None:
    stream = stream_factory(b"chunk")
    audio_session.streams.append(stream)
    microphone = LocalMicrophone(
        device_index,
        sample_rate=24_000,
        channels=2,
        frames_per_chunk=480,
        port_audio=cast(PortAudio, audio_session),
    )

    await microphone.start()
    await microphone.start()
    assert await anext(microphone.stream_chunks()) == b"chunk"
    await microphone.stop()
    await microphone.stop()

    assert microphone.sample_rate == 24_000
    assert microphone.channels == 2
    assert microphone.frames_per_chunk == 480
    assert not microphone.is_active
    assert audio_session.open_calls == [
        {
            "rate": 24_000,
            "channels": 2,
            "format": pyaudio.paInt16,
            "input": True,
            "input_device_index": device_index,
            "frames_per_buffer": 480,
        }
    ]
    stream.stop_stream.assert_called_once_with()
    stream.close.assert_called_once_with()
    assert audio_session.closed


async def test_streaming_requires_an_active_input() -> None:
    microphone = LocalMicrophone()

    with pytest.raises(RuntimeError, match="not active"):
        await anext(microphone.stream_chunks())


async def test_does_not_stop_a_stream_that_already_ended(
    audio_session: _Session,
    stream_factory: Callable[..., _Stream],
) -> None:
    stream = stream_factory(active=False)
    audio_session.streams.append(stream)
    microphone = LocalMicrophone(port_audio=cast(PortAudio, audio_session))

    await microphone.start()
    await microphone.stop()

    assert stream.stop_stream.call_count == 0
    assert stream.close.call_count == 1


async def test_recovers_from_input_overflow(
    audio_session: _Session,
    stream_factory: Callable[..., _Stream],
    caplog,
) -> None:
    overflow = OSError(-9988, "overflow")
    failed_stream = stream_factory(overflow)
    replacement = stream_factory(b"recovered")
    audio_session.streams.extend([failed_stream, replacement])
    microphone = LocalMicrophone(port_audio=cast(PortAudio, audio_session))

    await microphone.start()
    assert await anext(microphone.stream_chunks()) == b"recovered"
    await microphone.stop()

    assert len(audio_session.open_calls) == 2
    failed_stream.close.assert_called_once_with()
    assert "Audio input overflow" in caplog.text


class _StreamThatFails:
    def close(self) -> None:
        pass


class _WindowsDefault(Hardware):
    def __init__(self) -> None:
        self.current = "laptop"

    def device_id(self) -> str:
        return self.current

    def device_name(self) -> str:
        return self.current


def _following_microphone(
    audio_session: _Session, default: _WindowsDefault
) -> LocalMicrophone:
    return LocalMicrophone(
        port_audio=cast(PortAudio, audio_session),
        hardware_tracker=HardwareTracker(default, check_interval_seconds=0),
    )


async def test_listens_through_the_headset_once_it_becomes_the_default(
    audio_session: _Session,
    stream_factory: Callable[..., _Stream],
) -> None:
    laptop = stream_factory(b"laptop", b"laptop")
    headset = stream_factory(b"headset")
    audio_session.streams.extend([laptop, headset])
    default = _WindowsDefault()
    microphone = _following_microphone(audio_session, default)

    await microphone.start()
    chunks = microphone.stream_chunks()
    assert [await anext(chunks), await anext(chunks)] == [b"laptop", b"laptop"]
    default.current = "headset"
    assert await anext(chunks) == b"headset"
    assert await microphone.device_name() == "headset"
    await microphone.stop()

    laptop.close.assert_called_once_with()
    assert len(audio_session.open_calls) == 2


async def test_keeps_listening_when_the_default_microphone_is_unplugged(
    audio_session: _Session,
    stream_factory: Callable[..., _Stream],
) -> None:
    default = _WindowsDefault()
    default.current = "headset"

    class _UnpluggedHeadset(_StreamThatFails):
        def read(self, frames: int, *, exception_on_overflow: bool) -> bytes:
            default.current = "laptop"
            raise OSError(-9999, "device gone")

    laptop = stream_factory(b"laptop")
    audio_session.streams.extend([_UnpluggedHeadset(), laptop])
    microphone = _following_microphone(audio_session, default)

    await microphone.start()
    assert await anext(microphone.stream_chunks()) == b"laptop"
    await microphone.stop()


async def test_propagates_unexpected_read_errors(
    audio_session: _Session,
    stream_factory: Callable[..., _Stream],
) -> None:
    audio_session.streams.append(stream_factory(OSError(5, "device failed")))
    microphone = LocalMicrophone(3, port_audio=cast(PortAudio, audio_session))

    await microphone.start()
    with pytest.raises(OSError, match="device failed"):
        await anext(microphone.stream_chunks())
    await microphone.stop()

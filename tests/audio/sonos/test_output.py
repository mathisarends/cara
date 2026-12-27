import asyncio
from typing import cast

import numpy as np
import pytest
from sonosify import (
    AudioClip,
    AudioClipOptions,
    ClipLEDBehavior,
    ClipPriority,
    ClipStatus,
    ClipType,
    SpeakerClient,
    streaming_wav_header,
)

from cara.audio import SwitchableOutput
from cara.audio.echo_cancellation import PlaybackReference, ReferenceTapOutput
from cara.audio.sonos import SonosSettings, SonosSpeaker, speaker as sonos_speaker

_SAMPLE_RATE = 16_000
_QUARTER_SECOND_BYTES = _SAMPLE_RATE * 2 // 4
_HEADER = streaming_wav_header(_SAMPLE_RATE, 1, 2)


class FakeAudioClipStream:
    def __init__(self, status: ClipStatus = ClipStatus.DONE) -> None:
        self.written = bytearray()
        self._grown = asyncio.Condition()
        self.ended = False
        self.aborted = False
        self.closed = False
        self.fetched = True
        self.requested = asyncio.Event()
        self.finished = asyncio.Event()
        self.status = status

    async def write(self, data: bytes) -> None:
        async with self._grown:
            self.written.extend(data)
            self._grown.notify_all()

    async def wait_until_written(self, size: int) -> None:
        async with self._grown:
            await self._grown.wait_for(lambda: len(self.written) >= size)

    async def end(self) -> None:
        self.ended = True

    async def abort(self) -> None:
        self.aborted = True

    async def wait_until_fetched(self) -> None:
        await self.requested.wait()

    def close(self) -> None:
        self.closed = True

    async def wait_until_finished(self) -> AudioClip:
        await self.finished.wait()
        return AudioClip(
            id="clip-id",
            name="Cara",
            app_id="cara",
            status=self.status,
        )


class FakeSonosClient:
    ip = "192.168.1.42"

    def __init__(self, volume: int = 30) -> None:
        self.stream = FakeAudioClipStream()
        self.opened: list[dict[str, object]] = []
        self.closed = False
        self.volume = volume
        self.duck_durations: asyncio.Queue[int] = asyncio.Queue()
        self.unduck_calls = 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.close()

    async def get_volume(self) -> int:
        return self.volume

    async def duck(self, duration_millis: int) -> None:
        self.duck_durations.put_nowait(duration_millis)

    async def unduck(self) -> None:
        self.unduck_calls += 1

    async def stream_audio_clip(self, **kwargs: object) -> FakeAudioClipStream:
        self.opened.append(kwargs)
        return self.stream

    async def close(self) -> None:
        self.closed = True


def _output(client: FakeSonosClient) -> SonosSpeaker:
    settings = SonosSettings(ip_address=client.ip)
    return SonosSpeaker(settings, cast(SpeakerClient, client))


async def test_an_entered_sonos_speaker_connects_plays_and_closes_its_connection(
    monkeypatch,
) -> None:
    client = FakeSonosClient()

    def connect(ip_address: str) -> FakeSonosClient:
        assert ip_address == client.ip
        return client

    monkeypatch.setattr(sonos_speaker, "SpeakerClient", connect)
    settings = SonosSettings(ip_address=client.ip)
    async with SonosSpeaker(settings) as speaker:
        await speaker.start(sample_rate=_SAMPLE_RATE, channels=1)
        await speaker.stop()
        assert client.opened
        assert not client.closed
    assert client.closed


async def test_listening_renews_and_releases_ducking_through_echo_cancellation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sonos_speaker, "_DUCK_EXPIRY_SECONDS", 1)

    client = FakeSonosClient()
    sonos_output = _output(client)
    reference = PlaybackReference()
    output = ReferenceTapOutput(sonos_output, reference)
    async with asyncio.timeout(3):
        async with output.duck_while_listening():
            assert await client.duck_durations.get() == 1000
            assert await client.duck_durations.get() == 1000
            assert client.unduck_calls == 0
    assert client.unduck_calls == 1


async def test_start_opens_a_streaming_clip_and_writes_a_wav_header() -> None:
    client = FakeSonosClient()
    await _output(client).start(sample_rate=_SAMPLE_RATE, channels=1)

    assert client.opened == [
        {
            "local_host": None,
            "options": AudioClipOptions(
                app_id="cara",
                name="Cara",
                volume=45,
                priority=ClipPriority.HIGH,
                clip_type=ClipType.CUSTOM,
                led_behavior=ClipLEDBehavior.WHITE_LED_QUICK_BREATHING,
            ),
            "prebuffer_bytes": _QUARTER_SECOND_BYTES,
        }
    ]
    assert bytes(client.stream.written) == _HEADER


async def test_play_chunk_reaches_the_speaker_before_the_response_finishes() -> None:
    client = FakeSonosClient()
    output = _output(client)
    await output.start(sample_rate=_SAMPLE_RATE, channels=1)
    await output.play_chunk(b"\x01\x00\x02\x00")
    stream = client.stream

    assert bytes(stream.written) == _HEADER + b"\x01\x00\x02\x00"
    assert not stream.ended


async def test_silence_keeps_a_playing_clip_growing_while_speech_pauses() -> None:
    spoken_bytes = len(_HEADER) + 4
    more_than_one_silence_fill = 2 * _QUARTER_SECOND_BYTES

    client = FakeSonosClient()
    output = _output(client)
    await output.start(sample_rate=_SAMPLE_RATE, channels=1)
    await output.play_chunk(b"\x01\x00\x02\x00")
    client.stream.requested.set()
    async with asyncio.timeout(3):
        await client.stream.wait_until_written(
            spoken_bytes + more_than_one_silence_fill
        )
    await output.play_chunk(b"\x03\x00")
    stream = client.stream

    pcm = bytes(stream.written)[len(_HEADER) :]
    assert pcm[:4] == b"\x01\x00\x02\x00"
    assert pcm[-2:] == b"\x03\x00"
    assert pcm[4:-2] == bytes(len(pcm) - 6)


async def test_sonos_and_echo_reference_resume_on_the_same_sample() -> None:
    client = FakeSonosClient()
    speaker = _output(client)
    speakers = SwitchableOutput([speaker], speaker.settings.name)
    reference = PlaybackReference(_SAMPLE_RATE)
    async with speakers:
        output = ReferenceTapOutput(speakers, reference)
        await output.start(sample_rate=24_000, channels=1)
        await output.play_chunk(b"\x00\x10" * 480)
        client.stream.requested.set()
        async with asyncio.timeout(3):
            await client.stream.wait_until_written(len(_HEADER) + 24_000)
        await output.play_chunk(b"\x00\x20" * 36_000)
        client.stream.finished.set()
        await output.finish_response()

    rendered = np.frombuffer(client.stream.written, dtype="<i2", offset=len(_HEADER))
    positions = np.arange(0, rendered.size, 24_000 / _SAMPLE_RATE)
    expected = np.interp(positions, np.arange(rendered.size), rendered)
    assert reference.snapshot().pcm == expected.astype("<i2").tobytes()


async def test_finish_response_pads_short_responses_and_ends_the_stream() -> None:
    client = FakeSonosClient()
    output = _output(client)
    await output.start(sample_rate=_SAMPLE_RATE, channels=1)
    await output.play_chunk(b"\x01\x00\x02\x00")
    finish = asyncio.create_task(output.finish_response())
    await asyncio.sleep(0)
    client.stream.finished.set()
    async with asyncio.timeout(2):
        await finish
    stream = client.stream

    pcm = bytes(stream.written)[len(_HEADER) :]
    assert len(pcm) == 48_000
    assert pcm[:4] == b"\x01\x00\x02\x00"
    assert pcm[4:] == bytes(47_996)
    assert stream.ended
    assert stream.closed
    assert not stream.aborted


async def test_finish_response_leaves_long_responses_unpadded() -> None:
    client = FakeSonosClient()
    output = _output(client)
    await output.start(sample_rate=_SAMPLE_RATE, channels=1)
    await output.play_chunk(bytes(60_000))
    finish = asyncio.create_task(output.finish_response())
    await asyncio.sleep(0)
    client.stream.finished.set()
    async with asyncio.timeout(2):
        await finish
    stream = client.stream

    assert len(bytes(stream.written)) == len(_HEADER) + 60_000


@pytest.mark.parametrize(
    ("speaker_volume", "boost", "expected"),
    [(30, 15, 45), (95, 15, 100), (30, 0, None)],
)
async def test_clips_play_above_the_speakers_own_volume(
    speaker_volume: int, boost: int, expected: int | None
) -> None:
    client = FakeSonosClient(volume=speaker_volume)
    settings = SonosSettings(ip_address=client.ip, clip_volume_boost=boost)
    output = SonosSpeaker(settings, cast(SpeakerClient, client))
    await output.start(sample_rate=_SAMPLE_RATE, channels=1)

    options = client.opened[0]["options"]
    assert isinstance(options, AudioClipOptions)
    assert options.volume == expected


async def test_prebuffer_is_configurable() -> None:
    client = FakeSonosClient()
    settings = SonosSettings(ip_address=client.ip, clip_prebuffer_seconds=0.25)
    output = SonosSpeaker(settings, cast(SpeakerClient, client))
    await output.start(sample_rate=_SAMPLE_RATE, channels=1)

    assert client.opened[0]["prebuffer_bytes"] == 8_000


async def test_clear_buffer_aborts_a_running_stream() -> None:
    client = FakeSonosClient()
    output = _output(client)
    await output.start(sample_rate=_SAMPLE_RATE, channels=1)
    await output.play_chunk(b"\x00\x00")
    finish = asyncio.create_task(output.finish_response())
    await asyncio.sleep(0)
    await output.clear_buffer()
    await asyncio.gather(finish, return_exceptions=True)
    stream = client.stream

    assert stream.aborted
    assert stream.closed


async def test_finish_response_without_audio_discards_the_stream() -> None:
    client = FakeSonosClient()
    output = _output(client)
    await output.start(sample_rate=_SAMPLE_RATE, channels=1)
    await output.finish_response()
    stream = client.stream

    assert stream.aborted
    assert not stream.ended


async def test_finish_response_fails_when_sonos_rejects_clip() -> None:
    client = FakeSonosClient()
    client.stream = FakeAudioClipStream(ClipStatus.ERROR)
    client.stream.finished.set()
    output = _output(client)

    await output.start(sample_rate=_SAMPLE_RATE, channels=1)
    await output.play_chunk(b"\x00\x00")
    with pytest.raises(RuntimeError, match="audio clip was not played"):
        await output.finish_response()

    assert len(client.opened) == 1


async def test_stop_leaves_an_injected_client_open() -> None:
    client = FakeSonosClient()
    output = _output(client)

    await output.stop()

    assert not client.closed

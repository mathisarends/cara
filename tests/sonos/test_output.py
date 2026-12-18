import asyncio
from typing import cast

import pytest
from sonosify import (
    AudioClip,
    AudioClipOptions,
    ClipLEDBehavior,
    ClipPriority,
    ClipStatus,
    ClipType,
    SonosClient,
    streaming_wav_header,
)

from cara.extensions.echo_cancellation import PlaybackReference, ReferenceTapOutput
from cara.extensions.sonos import SonosSettings, SonosSpeaker
from cara.extensions.sonos import speaker as sonos_speaker

_SAMPLE_RATE = 16_000
_HEADER = streaming_wav_header(_SAMPLE_RATE, 1, 2)


class FakeAudioClipStream:
    def __init__(self, status: ClipStatus = ClipStatus.DONE) -> None:
        self.written = bytearray()
        self._grown = asyncio.Condition()
        self.ended = False
        self.aborted = False
        self.closed = False
        self.fetched = True
        # Set once Sonos requests the stream and starts playing it.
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
    return SonosSpeaker(settings, cast(SonosClient, client))


def test_an_entered_sonos_speaker_connects_plays_and_closes_its_connection(
    monkeypatch,
) -> None:
    async def run() -> None:
        client = FakeSonosClient()

        def connect(ip_address: str) -> FakeSonosClient:
            assert ip_address == client.ip
            return client

        monkeypatch.setattr(sonos_speaker, "SonosClient", connect)
        settings = SonosSettings(ip_address=client.ip)
        async with SonosSpeaker(settings) as speaker:
            await speaker.start(sample_rate=_SAMPLE_RATE, channels=1)
            await speaker.stop()
            assert client.opened
            assert not client.closed
        assert client.closed

    asyncio.run(run())


def test_listening_renews_and_releases_ducking_through_echo_cancellation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sonos_speaker, "_DUCK_SECONDS", 1)

    async def run() -> None:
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

    asyncio.run(run())


def test_start_opens_a_streaming_clip_and_writes_a_wav_header() -> None:
    async def run() -> FakeSonosClient:
        client = FakeSonosClient()
        await _output(client).start(sample_rate=_SAMPLE_RATE, channels=1)
        return client

    client = asyncio.run(run())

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
            # 0.25s of head start at 16 kHz mono 16-bit
            "prebuffer_bytes": 8_000,
        }
    ]
    assert bytes(client.stream.written) == _HEADER


def test_play_chunk_reaches_the_speaker_before_the_response_finishes() -> None:
    async def run() -> FakeAudioClipStream:
        client = FakeSonosClient()
        output = _output(client)
        await output.start(sample_rate=_SAMPLE_RATE, channels=1)
        await output.play_chunk(b"\x01\x00\x02\x00")
        return client.stream

    stream = asyncio.run(run())

    assert bytes(stream.written) == _HEADER + b"\x01\x00\x02\x00"
    assert not stream.ended


def test_silence_keeps_a_playing_clip_growing_while_speech_pauses() -> None:
    spoken_bytes = len(_HEADER) + 4
    half_a_second = _SAMPLE_RATE

    async def run() -> FakeAudioClipStream:
        client = FakeSonosClient()
        output = _output(client)
        await output.start(sample_rate=_SAMPLE_RATE, channels=1)
        await output.play_chunk(b"\x01\x00\x02\x00")
        client.stream.requested.set()
        # Sonos cuts off a clip whose stream stalls, as while the answer is written.
        # One filling is shorter than half a second, so the clip must keep growing.
        async with asyncio.timeout(3):
            await client.stream.wait_until_written(spoken_bytes + half_a_second)
        await output.play_chunk(b"\x03\x00")
        return client.stream

    stream = asyncio.run(run())

    pcm = bytes(stream.written)[len(_HEADER) :]
    assert pcm[:4] == b"\x01\x00\x02\x00"
    assert pcm[-2:] == b"\x03\x00"
    assert pcm[4:-2] == bytes(len(pcm) - 6)


def test_finish_response_pads_short_responses_and_ends_the_stream() -> None:
    async def run() -> FakeAudioClipStream:
        client = FakeSonosClient()
        output = _output(client)
        await output.start(sample_rate=_SAMPLE_RATE, channels=1)
        await output.play_chunk(b"\x01\x00\x02\x00")
        finish = asyncio.create_task(output.finish_response())
        await asyncio.sleep(0)
        client.stream.finished.set()
        async with asyncio.timeout(2):
            await finish
        return client.stream

    stream = asyncio.run(run())

    pcm = bytes(stream.written)[len(_HEADER) :]
    assert len(pcm) == 48_000
    assert pcm[:4] == b"\x01\x00\x02\x00"
    assert pcm[4:] == bytes(47_996)
    assert stream.ended
    assert stream.closed
    assert not stream.aborted


def test_finish_response_leaves_long_responses_unpadded() -> None:
    async def run() -> FakeAudioClipStream:
        client = FakeSonosClient()
        output = _output(client)
        await output.start(sample_rate=_SAMPLE_RATE, channels=1)
        await output.play_chunk(bytes(60_000))
        finish = asyncio.create_task(output.finish_response())
        await asyncio.sleep(0)
        client.stream.finished.set()
        async with asyncio.timeout(2):
            await finish
        return client.stream

    stream = asyncio.run(run())

    assert len(bytes(stream.written)) == len(_HEADER) + 60_000


@pytest.mark.parametrize(
    ("speaker_volume", "boost", "expected"),
    [(30, 15, 45), (95, 15, 100), (30, 0, None)],
)
def test_clips_play_above_the_speakers_own_volume(
    speaker_volume: int, boost: int, expected: int | None
) -> None:
    async def run() -> FakeSonosClient:
        client = FakeSonosClient(volume=speaker_volume)
        settings = SonosSettings(ip_address=client.ip, clip_volume_boost=boost)
        output = SonosSpeaker(settings, cast(SonosClient, client))
        await output.start(sample_rate=_SAMPLE_RATE, channels=1)
        return client

    client = asyncio.run(run())

    options = client.opened[0]["options"]
    assert isinstance(options, AudioClipOptions)
    assert options.volume == expected


def test_prebuffer_is_configurable() -> None:
    async def run() -> FakeSonosClient:
        client = FakeSonosClient()
        settings = SonosSettings(ip_address=client.ip, clip_prebuffer_seconds=0.25)
        output = SonosSpeaker(settings, cast(SonosClient, client))
        await output.start(sample_rate=_SAMPLE_RATE, channels=1)
        return client

    client = asyncio.run(run())

    assert client.opened[0]["prebuffer_bytes"] == 8_000


def test_clear_buffer_aborts_a_running_stream() -> None:
    async def run() -> FakeAudioClipStream:
        client = FakeSonosClient()
        output = _output(client)
        await output.start(sample_rate=_SAMPLE_RATE, channels=1)
        await output.play_chunk(b"\x00\x00")
        finish = asyncio.create_task(output.finish_response())
        await asyncio.sleep(0)
        await output.clear_buffer()
        await asyncio.gather(finish, return_exceptions=True)
        return client.stream

    stream = asyncio.run(run())

    assert stream.aborted
    assert stream.closed


def test_finish_response_without_audio_discards_the_stream() -> None:
    async def run() -> FakeAudioClipStream:
        client = FakeSonosClient()
        output = _output(client)
        await output.start(sample_rate=_SAMPLE_RATE, channels=1)
        await output.finish_response()
        return client.stream

    stream = asyncio.run(run())

    assert stream.aborted
    assert not stream.ended


def test_finish_response_fails_when_sonos_rejects_clip() -> None:
    client = FakeSonosClient()
    client.stream = FakeAudioClipStream(ClipStatus.ERROR)
    client.stream.finished.set()
    output = _output(client)

    async def run() -> None:
        await output.start(sample_rate=_SAMPLE_RATE, channels=1)
        await output.play_chunk(b"\x00\x00")
        await output.finish_response()

    with pytest.raises(RuntimeError, match="audio clip was not played"):
        asyncio.run(run())

    assert len(client.opened) == 1


def test_stop_leaves_an_injected_client_open() -> None:
    client = FakeSonosClient()
    output = _output(client)

    asyncio.run(output.stop())

    assert not client.closed

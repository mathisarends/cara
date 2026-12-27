import asyncio
from time import monotonic
from typing import cast

import numpy as np
import pytest
from sonosify import (
    AudioClip,
    AudioClipOptions,
    AudioClipTiming,
    ClipLEDBehavior,
    ClipPriority,
    ClipStatus,
    ClipType,
    SpeakerClient,
    TransportInfo,
    TransportState,
    streaming_wav_header,
)

from cara.audio import Ducking, SwitchableOutput
from cara.audio.echo_cancellation import (
    PlaybackReference,
    ReferenceAligner,
    ReferenceTapOutput,
    reference as reference_module,
)
from cara.audio.sonos import (
    SonosSettings,
    SonosSpeaker,
    ducking,
    speaker as sonos_speaker,
)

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
        self.timing = AudioClipTiming()
        self._requested = asyncio.Event()
        self._active = asyncio.Event()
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

    @property
    def fetched(self) -> bool:
        return self._requested.is_set()

    def request(self, at: float) -> None:
        self.timing = AudioClipTiming(requested_at=at)
        self._requested.set()

    def activate(self, at: float) -> None:
        self.timing = AudioClipTiming(
            requested_at=self.timing.requested_at, active_at=at
        )
        self._active.set()

    async def wait_until_fetched(self) -> None:
        await self._requested.wait()

    async def wait_until_active(self, *, timeout_seconds: float) -> float | None:
        async with asyncio.timeout(timeout_seconds):
            await self._active.wait()
        return self.timing.active_at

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
        self.transport = TransportState.PLAYING
        self.volume_changes: list[int] = []
        self.duck_durations: asyncio.Queue[int] = asyncio.Queue()
        self.unduck_calls = 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.close()

    async def get_volume(self) -> int:
        return self.volume

    async def get_transport_info(self) -> TransportInfo:
        return TransportInfo.model_validate({"CurrentTransportState": self.transport})

    async def set_volume(self, volume: int) -> None:
        self.volume_changes.append(volume)
        self.volume = volume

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
    monkeypatch.setattr(ducking, "_DUCK_EXPIRY_SECONDS", 1)

    client = FakeSonosClient()
    sonos_output = _output(client)
    reference = PlaybackReference()
    output = ReferenceTapOutput(sonos_output, reference)
    async with asyncio.timeout(3), sonos_output:
        await output.set_ducking(Ducking.SPEECH)
        assert await output.music_playing()
        assert await client.duck_durations.get() == 1000
        assert await client.duck_durations.get() == 1000
        assert client.unduck_calls == 0
    assert client.unduck_calls == 1


async def test_music_rises_partway_for_thinking_without_lowering_the_reply():
    client = FakeSonosClient(volume=40)
    async with _output(client) as speaker:
        await speaker.set_ducking(Ducking.SPEECH)
        await speaker.set_ducking(Ducking.THINKING)
        assert client.unduck_calls == 1
        assert client.volume == 30
        await speaker.start(sample_rate=_SAMPLE_RATE, channels=1)
        options = client.opened[0]["options"]
        assert isinstance(options, AudioClipOptions)
        assert options.volume == 55
        await speaker.set_ducking(Ducking.SPEECH)
        assert client.volume == 40
        assert client.duck_durations.qsize() == 2
        await speaker.set_ducking(Ducking.THINKING)
    assert client.volume_changes == [30, 40, 30, 40]


async def test_changing_the_volume_during_thinking_wins_over_restoration():
    client = FakeSonosClient(volume=40)
    async with _output(client) as speaker:
        await speaker.set_ducking(Ducking.THINKING)
        client.volume = 17
        await speaker.set_ducking(Ducking.SPEECH)
        assert await speaker.get_volume() == 17
        await speaker.set_ducking(Ducking.THINKING)
        await speaker.set_volume(13)
    assert client.volume == 13
    assert client.volume_changes == [30, 13, 13]


async def test_thinking_leaves_a_stopped_speaker_alone():
    client = FakeSonosClient()
    client.transport = TransportState.STOPPED
    async with _output(client) as speaker:
        await speaker.set_ducking(Ducking.SPEECH)
        await speaker.set_ducking(Ducking.THINKING)
    assert client.unduck_calls == 1
    assert client.volume_changes == []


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


async def test_reported_start_guides_echo_alignment_through_the_output_stack(
    monkeypatch, clock
) -> None:
    monkeypatch.setattr(sonos_speaker, "monotonic", clock)
    monkeypatch.setattr(reference_module, "monotonic", clock)
    client = FakeSonosClient()
    speaker = _output(client)
    speakers = SwitchableOutput([speaker], speaker.settings.name, clock=clock)
    reference = PlaybackReference(_SAMPLE_RATE)
    aligner = ReferenceAligner(reference)
    rng = np.random.default_rng(42)
    playback = rng.integers(-12000, 12000, _SAMPLE_RATE, dtype="<i2")
    async with speakers:
        output = ReferenceTapOutput(speakers, reference)
        await output.start(sample_rate=_SAMPLE_RATE, channels=1)
        await output.play_chunk(playback.tobytes())
        client.stream.request(0.0)
        waiting = asyncio.create_task(output.wait_for_playout())
        await asyncio.sleep(0)
        assert not waiting.done()
        assert output.playout_started_at is None

        client.stream.activate(0.4)
        clock.now = 1.0
        await asyncio.wait_for(waiting, timeout=1)
        assert output.playout_started_at == 0.4
        acoustic_delay = 0.02
        end = round((clock.now - 0.4 - acoustic_delay) * _SAMPLE_RATE)
        heard = playback[end - _SAMPLE_RATE // 10 : end].tobytes()
        assert aligner.read(heard) == heard
        assert aligner.is_aligned
        await output.clear_buffer()
        assert reference.playout_sample is None
        assert output.playout_started_at is None


async def test_missing_active_uses_the_request_until_a_late_report_arrives(
    monkeypatch,
) -> None:
    monkeypatch.setattr(sonos_speaker, "_ACTIVE_REPORT_TIMEOUT_SECONDS", 0.0)
    client = FakeSonosClient()
    settings = SonosSettings(ip_address=client.ip, clip_prebuffer_seconds=0.0)
    async with SonosSpeaker(settings, cast(SpeakerClient, client)) as output:
        await output.start(sample_rate=_SAMPLE_RATE, channels=1)
        client.stream.request(1.0)
        await output.wait_for_playout()
        assert output.playout_started_at == 1.0
        client.stream.activate(1.4)
        assert output.playout_started_at == 1.4

        client.stream = FakeAudioClipStream()
        await output.start(sample_rate=_SAMPLE_RATE, channels=1)
        assert output.playout_started_at is None
        with pytest.raises(TimeoutError):
            await output.wait_for_playout()


async def test_silence_budget_excludes_the_time_sonos_spends_buffering(
    monkeypatch, clock
) -> None:
    monkeypatch.setattr(sonos_speaker, "monotonic", clock)
    client = FakeSonosClient()
    stream = client.stream
    async with _output(client) as speaker:
        await speaker.start(sample_rate=_SAMPLE_RATE, channels=1)
        await speaker.play_chunk(bytes(_QUARTER_SECOND_BYTES))
        stream.request(clock.now)
        await asyncio.sleep(0)
        clock.now = 0.4
        primed = len(_HEADER) + round(0.3 * _SAMPLE_RATE) * 2
        async with asyncio.timeout(2):
            await stream.wait_until_written(primed)
            assert len(stream.written) == primed
            stream.activate(clock.now)
            clock.now += 0.15
            replenished = primed + round(0.15 * _SAMPLE_RATE) * 2
            await stream.wait_until_written(replenished)
            assert len(stream.written) == replenished


async def test_silence_keeps_a_playing_clip_growing_while_speech_pauses() -> None:
    spoken_bytes = len(_HEADER) + 4
    more_than_one_silence_fill = 2 * _QUARTER_SECOND_BYTES

    client = FakeSonosClient()
    output = _output(client)
    await output.start(sample_rate=_SAMPLE_RATE, channels=1)
    await output.play_chunk(b"\x01\x00\x02\x00")
    client.stream.request(monotonic())
    client.stream.activate(monotonic())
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
        client.stream.request(monotonic())
        client.stream.activate(monotonic())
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

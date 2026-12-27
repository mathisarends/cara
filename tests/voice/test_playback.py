import asyncio
from uuid import UUID

import pytest
from doubles import CHUNK, RecordingAudioOutput, settle

from cara.audio import AudioFormat
from cara.voice import playback
from cara.voice.backends import BackendAudioEnd, BackendAudioFrame, TurnRef
from cara.voice.playback import (
    PlaybackController,
    PlaybackFinished,
    PlaybackSignal,
    PlaybackStarted,
)

_CHUNK_SECONDS = len(CHUNK) / 2 / 24_000


class _FailingOutput(RecordingAudioOutput):
    async def play_chunk(self, chunk: bytes) -> None:
        raise OSError("speaker gone")


def _controller(
    output: RecordingAudioOutput, *, prebuffer_seconds: float = 0.0
) -> tuple[PlaybackController, list[PlaybackSignal]]:
    signals: list[PlaybackSignal] = []
    controller = PlaybackController(
        output,
        audio_format=AudioFormat(sample_rate=24_000),
        notify=signals.append,
        prebuffer_seconds=prebuffer_seconds,
    )
    return controller, signals


async def test_plays_the_selected_turn_and_reports_start_and_finish() -> None:
    output = RecordingAudioOutput()
    turn = TurnRef(UUID(int=10))

    controller, signals = _controller(output)
    await controller.select(turn)
    await controller.accept(BackendAudioFrame(turn, CHUNK))
    await controller.accept(BackendAudioEnd(turn))
    await settle()

    assert signals == [PlaybackStarted(turn), PlaybackFinished(turn)]
    assert output.chunks == [CHUNK]


async def test_holds_speech_back_until_the_prebuffer_is_full_or_the_response_ends() -> (
    None
):
    output = RecordingAudioOutput()
    long_turn, short_turn = TurnRef(UUID(int=20)), TurnRef(UUID(int=21))

    controller, signals = _controller(output, prebuffer_seconds=1.5 * _CHUNK_SECONDS)
    await controller.select(long_turn)
    await controller.accept(BackendAudioFrame(long_turn, CHUNK))
    await settle()
    assert signals == []
    assert output.chunks == []
    await controller.accept(BackendAudioFrame(long_turn, CHUNK))
    await settle()
    assert signals == [PlaybackStarted(long_turn)]
    assert output.chunks == [CHUNK, CHUNK]

    await controller.select(short_turn)
    await controller.accept(BackendAudioFrame(short_turn, CHUNK))
    await controller.accept(BackendAudioEnd(short_turn))
    await settle()
    assert output.chunks == [CHUNK, CHUNK, CHUNK]


async def test_buffers_again_after_the_output_ran_dry_instead_of_stuttering(
    monkeypatch, clock
) -> None:
    monkeypatch.setattr(playback, "monotonic", clock)
    output = RecordingAudioOutput()
    turn = TurnRef(UUID(int=22))

    controller, _ = _controller(output, prebuffer_seconds=1.5 * _CHUNK_SECONDS)
    await controller.select(turn)
    await controller.accept(BackendAudioFrame(turn, CHUNK))
    await controller.accept(BackendAudioFrame(turn, CHUNK))
    await settle()
    assert len(output.chunks) == 2
    clock.now += 3 * _CHUNK_SECONDS
    await controller.accept(BackendAudioFrame(turn, CHUNK))
    await settle()
    assert len(output.chunks) == 2
    await controller.accept(BackendAudioFrame(turn, CHUNK))
    await settle()
    assert len(output.chunks) == 4


async def test_drops_audio_of_turns_that_are_not_selected() -> None:
    output = RecordingAudioOutput()
    selected, other = TurnRef(UUID(int=11)), TurnRef(UUID(int=12))

    controller, signals = _controller(output)
    await controller.select(selected)
    await controller.accept(BackendAudioFrame(other, CHUNK))
    await controller.accept(BackendAudioEnd(other))
    await settle()

    assert signals == []
    assert output.chunks == []


async def test_selecting_another_turn_cancels_the_current_response() -> None:
    output = RecordingAudioOutput()
    first, second = TurnRef(UUID(int=13)), TurnRef(UUID(int=14))

    controller, signals = _controller(output)
    await controller.select(first)
    await controller.accept(BackendAudioFrame(first, CHUNK))
    await settle()
    await controller.select(second)
    await controller.accept(BackendAudioEnd(first))
    await settle()

    assert signals == [PlaybackStarted(first)]
    assert output.clear_calls == 1


async def test_an_output_failure_finishes_the_response_with_the_error() -> None:
    turn = TurnRef(UUID(int=15))

    controller, signals = _controller(_FailingOutput())
    await controller.select(turn)
    await controller.accept(BackendAudioFrame(turn, CHUNK))
    await settle()

    assert signals[-1].turn == turn
    assert isinstance(signals[-1], PlaybackFinished)
    assert isinstance(signals[-1].error, OSError)


async def test_interrupt_clears_the_output_and_drops_later_audio() -> None:
    output = RecordingAudioOutput()
    turn = TurnRef(UUID(int=16))

    controller, _ = _controller(output)
    await controller.select(turn)
    await controller.interrupt()
    await controller.accept(BackendAudioFrame(turn, CHUNK))
    await settle()

    assert output.chunks == []
    assert output.clear_calls == 1


async def test_speech_meter_follows_buffered_playout_and_drops_interrupted_audio(
    monkeypatch, clock
) -> None:
    monkeypatch.setattr(playback, "monotonic", clock)

    class BufferedSpeaker(RecordingAudioOutput):
        def __init__(self) -> None:
            super().__init__()
            self.fetched = asyncio.Event()

        async def wait_for_playout(self) -> None:
            await self.fetched.wait()

    speaker = BufferedSpeaker()
    controller, _ = _controller(speaker)
    read_level = controller.observe_speech()
    turn = TurnRef(UUID(int=17))
    await controller.select(turn)
    loud = (12000).to_bytes(2, "little") * 4800
    await controller.accept(BackendAudioFrame(turn, loud + bytes(len(loud))))
    await settle()
    assert read_level(turn.id) == 0
    speaker.fetched.set()
    await settle()
    assert read_level(turn.id) == 1
    assert read_level(UUID(int=18)) == 0
    clock.now += 0.23
    assert read_level(turn.id) == 0
    await controller.accept(BackendAudioFrame(turn, loud))
    await controller.interrupt()
    assert read_level(turn.id) == 0


async def test_interrupt_reports_how_much_of_the_response_the_speaker_played(
    monkeypatch, clock
) -> None:
    monkeypatch.setattr(playback, "monotonic", clock)

    class BufferedSpeaker(RecordingAudioOutput):
        def __init__(self) -> None:
            super().__init__()
            self.fetched = asyncio.Event()

        async def wait_for_playout(self) -> None:
            await self.fetched.wait()

    speaker = BufferedSpeaker()
    controller, _ = _controller(speaker)
    turn = TurnRef(UUID(int=19))
    await controller.select(turn)
    await controller.accept(BackendAudioFrame(turn, bytes(48_000)))
    await settle()
    speaker.fetched.set()
    await settle()
    clock.now += 0.2
    played_while_playing = await controller.interrupt()
    speaker.fetched = asyncio.Event()
    second = TurnRef(UUID(int=20))
    await controller.select(second)
    await controller.accept(BackendAudioFrame(second, bytes(48_000)))
    await settle()
    played_before_playout = await controller.interrupt()
    assert played_while_playing == pytest.approx(0.2)
    assert played_before_playout == 0


async def test_interrupt_counts_from_the_reported_start_even_when_the_waiter_runs_late(
    monkeypatch, clock
) -> None:
    monkeypatch.setattr(playback, "monotonic", clock)

    class ReportingSpeaker(RecordingAudioOutput):
        @property
        def playout_started_at(self) -> float:
            return 0.4

        async def wait_for_playout(self) -> None:
            clock.now = 0.55

    speaker = ReportingSpeaker()
    controller, _ = _controller(speaker)
    turn = TurnRef(UUID(int=21))
    await controller.select(turn)
    await controller.accept(BackendAudioFrame(turn, bytes(48_000)))
    await settle()
    clock.now = 0.7
    assert await controller.interrupt() == pytest.approx(0.3)

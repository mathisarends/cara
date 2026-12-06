import asyncio
from uuid import UUID

from doubles import CHUNK, RecordingAudioOutput, settle

from cara.audio import AudioFormat
from cara.speech import PrerenderedAudio
from cara.voice.playback import (
    PlaybackController,
    PlaybackFinished,
    PlaybackSignal,
    PlaybackStarted,
)
from cara.voice.spoken import BackendAudioEnd, BackendAudioFrame, TurnRef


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


def test_plays_the_selected_turn_and_reports_start_and_finish() -> None:
    output = RecordingAudioOutput()
    turn = TurnRef(UUID(int=10))

    async def run() -> list[PlaybackSignal]:
        controller, signals = _controller(output)
        await controller.select(turn)
        await controller.accept(BackendAudioFrame(turn, CHUNK))
        await controller.accept(BackendAudioEnd(turn))
        await settle()
        return signals

    assert asyncio.run(run()) == [PlaybackStarted(turn), PlaybackFinished(turn)]
    assert output.chunks == [CHUNK]


def test_holds_speech_back_until_the_prebuffer_is_full_or_the_response_ends() -> None:
    output = RecordingAudioOutput()
    long_turn, short_turn = TurnRef(UUID(int=20)), TurnRef(UUID(int=21))

    async def run() -> None:
        # CHUNK holds about 53 ms of audio at 24 kHz.
        controller, signals = _controller(output, prebuffer_seconds=0.1)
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

    asyncio.run(run())


def test_prerendered_speech_plays_at_once_without_waiting_for_the_prebuffer() -> None:
    output = RecordingAudioOutput()
    turn = TurnRef(UUID(int=22))
    clip = PrerenderedAudio(CHUNK)

    async def run() -> None:
        # A stock acknowledgement plays while the answer is still being written.
        controller, signals = _controller(output, prebuffer_seconds=1.0)
        await controller.select(turn)
        await controller.accept(BackendAudioFrame(turn, clip))
        await settle()
        assert signals == [PlaybackStarted(turn)]
        assert output.chunks == [clip]

    asyncio.run(run())


def test_buffers_again_after_the_output_ran_dry_instead_of_stuttering() -> None:
    output = RecordingAudioOutput()
    turn = TurnRef(UUID(int=22))

    async def run() -> None:
        controller, _ = _controller(output, prebuffer_seconds=0.1)
        await controller.select(turn)
        await controller.accept(BackendAudioFrame(turn, CHUNK))
        await controller.accept(BackendAudioFrame(turn, CHUNK))
        await settle()
        assert len(output.chunks) == 2
        # The released 106 ms play out before synthesis delivers more.
        await asyncio.sleep(0.15)
        await controller.accept(BackendAudioFrame(turn, CHUNK))
        await settle()
        assert len(output.chunks) == 2
        await controller.accept(BackendAudioFrame(turn, CHUNK))
        await settle()
        assert len(output.chunks) == 4

    asyncio.run(run())


def test_drops_audio_of_turns_that_are_not_selected() -> None:
    output = RecordingAudioOutput()
    selected, other = TurnRef(UUID(int=11)), TurnRef(UUID(int=12))

    async def run() -> list[PlaybackSignal]:
        controller, signals = _controller(output)
        await controller.select(selected)
        await controller.accept(BackendAudioFrame(other, CHUNK))
        await controller.accept(BackendAudioEnd(other))
        await settle()
        return signals

    assert asyncio.run(run()) == []
    assert output.chunks == []


def test_selecting_another_turn_cancels_the_current_response() -> None:
    output = RecordingAudioOutput()
    first, second = TurnRef(UUID(int=13)), TurnRef(UUID(int=14))

    async def run() -> list[PlaybackSignal]:
        controller, signals = _controller(output)
        await controller.select(first)
        await controller.accept(BackendAudioFrame(first, CHUNK))
        await settle()
        await controller.select(second)
        await controller.accept(BackendAudioEnd(first))
        await settle()
        return signals

    assert asyncio.run(run()) == [PlaybackStarted(first)]
    assert output.clear_calls == 1


def test_an_output_failure_finishes_the_response_with_the_error() -> None:
    turn = TurnRef(UUID(int=15))

    async def run() -> list[PlaybackSignal]:
        controller, signals = _controller(_FailingOutput())
        await controller.select(turn)
        await controller.accept(BackendAudioFrame(turn, CHUNK))
        await settle()
        return signals

    signals = asyncio.run(run())

    assert signals[-1].turn == turn
    assert isinstance(signals[-1], PlaybackFinished)
    assert isinstance(signals[-1].error, OSError)


def test_interrupt_clears_the_output_and_drops_later_audio() -> None:
    output = RecordingAudioOutput()
    turn = TurnRef(UUID(int=16))

    async def run() -> None:
        controller, _ = _controller(output)
        await controller.select(turn)
        await controller.interrupt()
        await controller.accept(BackendAudioFrame(turn, CHUNK))
        await settle()

    asyncio.run(run())

    assert output.chunks == []
    assert output.clear_calls == 1


def test_speech_meter_follows_buffered_playout_and_drops_interrupted_audio() -> None:
    class BufferedSpeaker(RecordingAudioOutput):
        def __init__(self) -> None:
            super().__init__()
            self.fetched = asyncio.Event()

        async def wait_for_playout(self) -> None:
            await self.fetched.wait()

    async def run() -> None:
        speaker = BufferedSpeaker()
        controller, _ = _controller(speaker)
        read_level = controller.observe_speech()
        turn = TurnRef(UUID(int=17))
        await controller.select(turn)
        # A network speaker accepts this entire packet before fetching the clip.
        loud = (12000).to_bytes(2, "little") * 4800
        await controller.accept(BackendAudioFrame(turn, loud + bytes(len(loud))))
        await settle()
        assert read_level(turn.id) == 0
        speaker.fetched.set()
        await settle()
        assert read_level(turn.id) == 1
        assert read_level(UUID(int=18)) == 0
        await asyncio.sleep(0.23)
        assert read_level(turn.id) == 0
        await controller.accept(BackendAudioFrame(turn, loud))
        await controller.interrupt()
        assert read_level(turn.id) == 0

    asyncio.run(run())


def test_interrupt_reports_how_much_of_the_response_the_speaker_played() -> None:
    class BufferedSpeaker(RecordingAudioOutput):
        def __init__(self) -> None:
            super().__init__()
            self.fetched = asyncio.Event()

        async def wait_for_playout(self) -> None:
            await self.fetched.wait()

    async def run() -> tuple[float, float]:
        speaker = BufferedSpeaker()
        controller, _ = _controller(speaker)
        turn = TurnRef(UUID(int=19))
        await controller.select(turn)
        # A whole second reaches a network speaker before it starts playing.
        await controller.accept(BackendAudioFrame(turn, bytes(48_000)))
        await settle()
        speaker.fetched.set()
        await asyncio.sleep(0.2)
        played_while_playing = await controller.interrupt()
        speaker.fetched = asyncio.Event()
        second = TurnRef(UUID(int=20))
        await controller.select(second)
        await controller.accept(BackendAudioFrame(second, bytes(48_000)))
        await settle()
        played_before_playout = await controller.interrupt()
        return played_while_playing, played_before_playout

    played_while_playing, played_before_playout = asyncio.run(run())
    assert 0.15 < played_while_playing < 0.5
    assert played_before_playout == 0

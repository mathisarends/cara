import asyncio
import logging
from collections import deque
from collections.abc import AsyncGenerator, AsyncIterator, Callable
from dataclasses import dataclass
from time import monotonic
from uuid import UUID

from cara.audio import AudioFormat, AudioOutput, AudioPlayback, AudioPlayer
from cara.speech import PrerenderedAudio

from .envelope import SpeechEnvelope
from .spoken import (
    BackendAudio,
    BackendAudioEnd,
    BackendAudioFrame,
    TurnRef,
)

logger = logging.getLogger(__name__)

_END = object()


@dataclass(frozen=True, slots=True)
class PlaybackStarted:
    """The first chunk of the turn's response reached the output."""

    turn: TurnRef


@dataclass(frozen=True, slots=True)
class PlaybackFinished:
    """The output played the turn's complete response, or failed to."""

    turn: TurnRef
    error: Exception | None = None


type PlaybackSignal = PlaybackStarted | PlaybackFinished


class PlaybackController(AudioPlayback):
    """Plays the selected turn's streamed response and clips on one output."""

    def __init__(
        self,
        output: AudioOutput,
        *,
        audio_format: AudioFormat,
        notify: Callable[[PlaybackSignal], None],
        queue_size: int = 8,
        prebuffer_seconds: float = 0.0,
    ) -> None:
        if queue_size <= 0:
            raise ValueError("queue_size must be positive")
        self._player = AudioPlayer(output)
        self._output = output
        self._format = audio_format
        self._notify = notify
        self._queue_size = queue_size
        self._prebuffer_bytes = _prebuffer_bytes(audio_format, prebuffer_seconds)
        self._selected: TurnRef | None = None
        self._response: _Response | None = None
        self._metered_turn: tuple[UUID, SpeechEnvelope] | None = None
        self._metering = False

    def observe_speech(self) -> Callable[[UUID], float]:
        """Enable the playback meter and return a reader scoped to a voice turn."""
        self._metering = True
        return self._speech_level

    async def play(self, audio: bytes) -> None:
        await self._player.play(audio)

    async def select(self, turn: TurnRef) -> None:
        """Accept the response of ``turn`` and drop audio of every other turn."""
        if turn == self._selected:
            return
        # Select before awaiting, so audio accepted meanwhile is judged
        # against the new turn.
        self._selected = turn
        await self._cancel_response()

    async def release(self, turn: TurnRef) -> None:
        if turn != self._selected:
            return
        self._selected = None
        await self._cancel_response()

    async def accept(self, audio: BackendAudio) -> None:
        """Queue backend audio, waiting while the output is behind."""
        if audio.turn != self._selected:
            return
        if self._response is None:
            self._response = self._start_response(audio.turn)
        match audio:
            case BackendAudioFrame(pcm=pcm) if pcm:
                await self._response.put(pcm)
            case BackendAudioEnd():
                await self._response.put(_END)

    async def interrupt(self) -> float:
        """Stop playing and return how many seconds of the response had played."""
        response = self._response
        played_seconds = 0.0
        if response is not None:
            played_seconds = response.played_seconds(monotonic())
        self._selected = None
        await self._cancel_response()
        await self._player.interrupt()
        return played_seconds

    async def stop(self) -> None:
        await self.interrupt()
        await self._player.stop()

    def _speech_level(self, turn_id: UUID) -> float:
        metered = self._metered_turn
        if metered is None or metered[0] != turn_id:
            return 0.0
        return metered[1].level(monotonic())

    def _start_response(self, turn: TurnRef) -> "_Response":
        queue: asyncio.Queue[bytes | object] = asyncio.Queue(self._queue_size)
        clock = _PlayoutClock()
        task = asyncio.create_task(
            self._play_response(turn, queue, clock),
            name=f"voice-playback-{turn.id}",
        )
        return _Response(queue, task, clock)

    async def _play_response(
        self,
        turn: TurnRef,
        queue: asyncio.Queue[bytes | object],
        clock: "_PlayoutClock",
    ) -> None:
        clock_task: asyncio.Task[None] | None = None
        envelope: SpeechEnvelope | None = None
        bytes_per_second = _bytes_per_second(self._format)

        async def chunks() -> AsyncIterator[bytes]:
            nonlocal clock_task, envelope
            buffered = _jitter_buffered(queue, self._format, self._prebuffer_bytes)
            async for chunk in buffered:
                now = monotonic()
                if self._metering and envelope is None:
                    envelope = SpeechEnvelope(self._format)
                    self._metered_turn = (turn.id, envelope)
                if clock_task is None:
                    clock_task = asyncio.create_task(self._start_clock(clock, envelope))
                clock.append(len(chunk) / bytes_per_second, now)
                if envelope is not None:
                    envelope.append(chunk, now)
                yield chunk

        try:
            await self._player.stream(
                chunks(),
                sample_rate=self._format.sample_rate,
                channels=self._format.channels,
                on_first_chunk=lambda: self._notify(PlaybackStarted(turn)),
            )
        except asyncio.CancelledError:
            raise
        except Exception as error:  # noqa: BLE001 - forward the device error to the turn owner
            self._notify(PlaybackFinished(turn, error))
            return
        finally:
            if self._metered_turn is not None and self._metered_turn[1] is envelope:
                self._metered_turn = None
            if clock_task is not None:
                clock_task.cancel()
                await asyncio.gather(clock_task, return_exceptions=True)
        self._notify(PlaybackFinished(turn))

    async def _start_clock(
        self, clock: "_PlayoutClock", envelope: SpeechEnvelope | None
    ) -> None:
        try:
            await self._output.wait_for_playout()
            now = monotonic()
            clock.start(now)
            if envelope is not None:
                envelope.start(now)
        except Exception:
            logger.exception("Could not anchor speech feedback to the audio output")

    async def _cancel_response(self) -> None:
        self._metered_turn = None
        response, self._response = self._response, None
        if response is not None:
            await response.cancel()


@dataclass(frozen=True, slots=True)
class _Span:
    """Where one chunk of audio plays on the output's clock, in seconds."""

    start: float
    end: float


class _PlayoutClock:
    """How much of a response's audio has played, on the output's clock.

    Audio handed to the output plays back to back from the moment the output
    starts playing it. When the output ran dry, later audio starts on arrival.
    """

    def __init__(self) -> None:
        self._origin: float | None = None
        self._end = 0.0
        self._spans: list[_Span] = []

    def start(self, now: float) -> None:
        if self._origin is None:
            self._origin = now

    def append(self, seconds: float, now: float) -> None:
        start = max(self._end, self._position(now))
        self._end = start + seconds
        span = _Span(start, self._end)
        self._spans.append(span)

    def played_seconds(self, now: float) -> float:
        position = self._position(now)
        return sum(
            max(0.0, min(span.end, position) - span.start) for span in self._spans
        )

    def _position(self, now: float) -> float:
        return 0.0 if self._origin is None else now - self._origin


class _Response:
    def __init__(
        self,
        queue: asyncio.Queue[bytes | object],
        task: asyncio.Task[None],
        clock: _PlayoutClock,
    ) -> None:
        self._queue = queue
        self._task = task
        self._clock = clock

    def played_seconds(self, now: float) -> float:
        return self._clock.played_seconds(now)

    async def put(self, item: bytes | object) -> None:
        if self._task.done():
            return
        enqueue = asyncio.create_task(self._queue.put(item))
        try:
            await asyncio.wait(
                (enqueue, self._task), return_when=asyncio.FIRST_COMPLETED
            )
        finally:
            if not enqueue.done():
                enqueue.cancel()
                await asyncio.gather(enqueue, return_exceptions=True)

    async def cancel(self) -> None:
        self._task.cancel()
        await asyncio.gather(self._task, return_exceptions=True)


def _prebuffer_bytes(audio_format: AudioFormat, seconds: float) -> int:
    if seconds < 0:
        raise ValueError("prebuffer_seconds must not be negative")
    frame_size = audio_format.channels * audio_format.sample_width
    return round(seconds * audio_format.sample_rate) * frame_size


async def _jitter_buffered(
    queue: asyncio.Queue[bytes | object],
    audio_format: AudioFormat,
    prebuffer_bytes: int,
) -> AsyncGenerator[bytes]:
    """Release a response once enough of it is ahead to play without gaps.

    Synthesis delivers speech in bursts, phrase by phrase, so playing each
    burst as it arrives stutters whenever the next one is late. Holding back
    ``prebuffer_bytes`` first trades a little latency for a smooth voice. If
    the output still runs dry, it waits for a full buffer again rather than
    playing every late fragment on its own. ``PrerenderedAudio``, such as a
    stock acknowledgement, is whole when it arrives and plays at once.
    """
    bytes_per_second = _bytes_per_second(audio_format)
    pending: deque[bytes] = deque()
    pending_bytes = 0
    ended = False
    # When the audio released so far has played out, or None while buffering.
    playable_until: float | None = None

    def keep(item: bytes | object) -> None:
        nonlocal pending_bytes, ended
        if item is _END:
            ended = True
        elif isinstance(item, bytes) and item:
            pending.append(item)
            pending_bytes += len(item)

    while True:
        if not pending:
            if ended:
                return
            item = await queue.get()
            keep(item)
            if playable_until is not None and monotonic() > playable_until:
                logger.info("Speech output ran dry; buffering again")
                playable_until = None
        # Take everything that already arrived, so the lead can grow beyond
        # the queue's bound while the output plays.
        while not ended and not queue.empty():
            keep(queue.get_nowait())
        if playable_until is None:
            while (
                not ended
                and pending_bytes < prebuffer_bytes
                and not _holds_prerendered(pending)
            ):
                item = await queue.get()
                keep(item)
        if not pending:
            continue
        chunk = pending.popleft()
        pending_bytes -= len(chunk)
        now = monotonic()
        playable_from = now if playable_until is None else max(playable_until, now)
        playable_until = playable_from + len(chunk) / bytes_per_second
        yield chunk


def _holds_prerendered(pending: deque[bytes]) -> bool:
    return any(isinstance(chunk, PrerenderedAudio) for chunk in pending)


def _bytes_per_second(audio_format: AudioFormat) -> int:
    return audio_format.sample_rate * audio_format.channels * audio_format.sample_width

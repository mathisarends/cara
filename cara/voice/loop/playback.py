from __future__ import annotations

import asyncio
import logging
from collections import deque
from collections.abc import AsyncGenerator, AsyncIterator, Callable
from dataclasses import dataclass
from time import monotonic
from uuid import UUID

from cara.audio import (
    AudioFormat,
    AudioOutput,
    AudioPlayback,
    AudioPlayer,
    PlayoutClock,
)
from cara.voice.backend import BackendAudio, BackendAudioEnd, BackendAudioFrame, TurnRef
from cara.voice.conversation_audio import ConversationAudio

from .ducking import ConversationDucking
from .envelope import SpeechEnvelope, audible_pcm

logger = logging.getLogger(__name__)

_END = object()


@dataclass(frozen=True, slots=True)
class PlaybackStarted:
    turn: TurnRef


@dataclass(frozen=True, slots=True)
class PlaybackFinished:
    turn: TurnRef
    error: Exception | None = None


type PlaybackSignal = PlaybackStarted | PlaybackFinished


class PlaybackController(AudioPlayback):
    def __init__(
        self,
        output: AudioOutput,
        *,
        audio_format: AudioFormat,
        notify: Callable[[PlaybackSignal], None],
        queue_size: int = 8,
        prebuffer_seconds: float = 0.0,
        ducking: ConversationDucking | None = None,
    ) -> None:
        if queue_size <= 0:
            raise ValueError("queue_size must be positive")
        self._player = AudioPlayer(output)
        self._ducking = ducking
        self._output = output
        self._format = audio_format
        self._notify = notify
        self._queue_size = queue_size
        self._prebuffer_bytes = _prebuffer_bytes(audio_format, prebuffer_seconds)
        self._selected: TurnRef | None = None
        self._recording: ConversationAudio | None = None
        self._response: _Response | None = None
        self._metered_turn: tuple[UUID, SpeechEnvelope] | None = None
        self._metering = False

    def observe_speech(self) -> Callable[[UUID], float]:
        self._metering = True
        return self._speech_level

    async def play(self, audio: bytes) -> None:
        await self._player.play(audio)

    async def select(
        self, turn: TurnRef, *, recording: ConversationAudio | None = None
    ) -> None:
        if turn == self._selected:
            return
        self._selected = turn
        self._recording = recording
        await self._cancel_response()

    async def release(self, turn: TurnRef) -> None:
        if turn != self._selected:
            return
        self._selected = None
        self._recording = None
        await self._cancel_response()

    async def accept(self, audio: BackendAudio) -> None:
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
        response = self._response
        played_seconds = 0.0
        if response is not None:
            played_seconds = response.played_seconds(monotonic())
        self._selected = None
        self._recording = None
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

    def _start_response(self, turn: TurnRef) -> _Response:
        queue: asyncio.Queue[bytes | object] = asyncio.Queue(self._queue_size)
        clock = PlayoutClock()
        task = asyncio.create_task(
            self._play_response(turn, queue, clock, recording=self._recording),
            name=f"voice-playback-{turn.id}",
        )
        return _Response(queue, task, clock)

    async def _play_response(
        self,
        turn: TurnRef,
        queue: asyncio.Queue[bytes | object],
        clock: PlayoutClock,
        *,
        recording: ConversationAudio | None,
    ) -> None:
        clock_task: asyncio.Task[None] | None = None
        envelope = self._start_metering(turn)
        recorded: list[bytes] | None = [] if recording is not None else None

        async def chunks() -> AsyncIterator[bytes]:
            nonlocal clock_task
            buffered = _jitter_buffered(queue, self._format, self._prebuffer_bytes)
            async for chunk in buffered:
                now = await self._queue_playout(clock, chunk, recorded)
                if clock_task is None:
                    clock_task = asyncio.create_task(self._start_clock(clock, envelope))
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
            clock.start(monotonic())
        except asyncio.CancelledError:
            raise
        except Exception as error:  # noqa: BLE001 - forward the device error to the turn owner
            clock.stop(monotonic())
            self._notify(PlaybackFinished(turn, error))
            return
        finally:
            if recording is not None and recorded:
                recording.reply(recorded, self._format, clock)
            if self._metered_turn is not None and self._metered_turn[1] is envelope:
                self._metered_turn = None
            if clock_task is not None:
                clock_task.cancel()
                await asyncio.gather(clock_task, return_exceptions=True)
        self._notify(PlaybackFinished(turn))

    def _start_metering(self, turn: TurnRef) -> SpeechEnvelope | None:
        if not self._metering:
            return None
        envelope = SpeechEnvelope(self._format)
        self._metered_turn = (turn.id, envelope)
        return envelope

    async def _queue_playout(
        self, clock: PlayoutClock, chunk: bytes, recorded: list[bytes] | None
    ) -> float:
        ducking = self._ducking if audible_pcm(chunk) else None
        if ducking is not None:
            await ducking.speech()
        now = monotonic()
        clock.append(len(chunk) / _bytes_per_second(self._format), now)
        if recorded is not None:
            recorded.append(chunk)
        if ducking is not None:
            ducking.waiting(clock)
        return now

    async def _start_clock(
        self, clock: PlayoutClock, envelope: SpeechEnvelope | None
    ) -> None:
        try:
            await self._output.wait_for_playout()
            started_at = self._output.playout_started_at
            if started_at is None:
                started_at = monotonic()
            clock.start(started_at)
            if self._ducking is not None:
                self._ducking.waiting(clock)
            if envelope is not None:
                envelope.start(started_at)
        except Exception:
            logger.exception("Could not anchor speech feedback to the audio output")

    async def _cancel_response(self) -> None:
        self._metered_turn = None
        response, self._response = self._response, None
        if response is not None:
            await response.cancel()


class _Response:
    def __init__(
        self,
        queue: asyncio.Queue[bytes | object],
        task: asyncio.Task[None],
        clock: PlayoutClock,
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
        self._clock.stop(monotonic())
        self._task.cancel()
        await asyncio.gather(self._task, return_exceptions=True)


def _prebuffer_bytes(audio_format: AudioFormat, seconds: float) -> int:
    if seconds < 0:
        raise ValueError("prebuffer_seconds must not be negative")
    frame_size = audio_format.channels * audio_format.sample_width
    return round(seconds * audio_format.sample_rate) * frame_size


class _PendingSpeech:
    def __init__(self, queue: asyncio.Queue[bytes | object]) -> None:
        self._queue = queue
        self._chunks: deque[bytes] = deque()
        self._size = 0
        self._ended = False

    @property
    def ended(self) -> bool:
        return self._ended

    @property
    def is_empty(self) -> bool:
        return not self._chunks

    async def fill(self, minimum_bytes: int) -> None:
        while not self._ended and self._size < minimum_bytes:
            await self.receive()

    async def receive(self) -> None:
        item = await self._queue.get()
        self._keep(item)

    def receive_ready(self) -> None:
        while not self._ended and not self._queue.empty():
            self._keep(self._queue.get_nowait())

    def take(self) -> bytes:
        chunk = self._chunks.popleft()
        self._size -= len(chunk)
        return chunk

    def _keep(self, item: bytes | object) -> None:
        if item is _END:
            self._ended = True
        elif isinstance(item, bytes) and item:
            self._chunks.append(item)
            self._size += len(item)


async def _jitter_buffered(
    queue: asyncio.Queue[bytes | object],
    audio_format: AudioFormat,
    prebuffer_bytes: int,
) -> AsyncGenerator[bytes]:
    bytes_per_second = _bytes_per_second(audio_format)
    pending = _PendingSpeech(queue)
    playable_until: float | None = None
    while True:
        if pending.is_empty:
            if pending.ended:
                return
            await pending.receive()
            if playable_until is not None and monotonic() > playable_until:
                logger.info("Speech output ran dry; buffering again")
                playable_until = None
        pending.receive_ready()
        if playable_until is None:
            await pending.fill(prebuffer_bytes)
        if pending.is_empty:
            continue
        chunk = pending.take()
        now = monotonic()
        playable_from = now if playable_until is None else max(playable_until, now)
        playable_until = playable_from + len(chunk) / bytes_per_second
        yield chunk


def _bytes_per_second(audio_format: AudioFormat) -> int:
    return audio_format.sample_rate * audio_format.channels * audio_format.sample_width

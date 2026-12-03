from asyncio import sleep
from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager
from time import monotonic

import numpy as np

from cara.audio import AudioInput, AudioOutput, EchoPresence

from .alignment import ReferenceAligner
from .ports import EchoCanceller
from .reference import PlaybackReference

_BYTES_PER_SAMPLE = 2


class ReferenceTapOutput(AudioOutput):
    def __init__(self, output: AudioOutput, reference: PlaybackReference):
        self._output = output
        self._reference = reference
        self._converter: _ReferenceConverter | None = None
        self._render_until = 0.0
        self._max_lead = reference.history_seconds / 2
        self._bytes_per_second = 0
        self._chunk_bytes = 0
        self._interrupt_count = 0

    @property
    def is_playing(self) -> bool:
        return self._output.is_playing

    def duck_while_listening(self) -> AbstractAsyncContextManager[None]:
        return self._output.duck_while_listening()

    async def wait_for_playout(self) -> None:
        await self._output.wait_for_playout()

    async def start(self, *, sample_rate: int, channels: int) -> None:
        await self._output.start(sample_rate=sample_rate, channels=channels)
        self._reference.start_playback()
        self._converter = _ReferenceConverter(
            sample_rate, channels, self._reference.sample_rate
        )
        self._render_until = 0.0
        frame_width = _BYTES_PER_SAMPLE * channels
        self._bytes_per_second = sample_rate * frame_width
        self._chunk_bytes = (
            max(1, int(min(0.25, self._max_lead) * sample_rate)) * frame_width
        )

    async def stop(self) -> None:
        self._interrupt_count += 1
        self._converter = None
        generation = self._reference.generation
        try:
            await self._output.stop()
        finally:
            if generation == self._reference.generation:
                self._reference.finish_playback()

    async def play_chunk(self, chunk: bytes) -> None:
        converter = self._converter
        if converter is None:
            raise RuntimeError("Audio output format is not configured.")
        converter.validate_chunk(chunk)
        interrupt_count = self._interrupt_count
        # A network speaker can accept a whole TTS response before the room
        # hears the first word. Reserve half the history for acoustic delay.
        for start in range(0, len(chunk), self._chunk_bytes):
            part = chunk[start : start + self._chunk_bytes]
            duration = len(part) / self._bytes_per_second
            wait = self._render_until + duration - self._max_lead - monotonic()
            if wait > 0:
                await sleep(wait)
            if (
                converter is not self._converter
                or interrupt_count != self._interrupt_count
            ):
                return
            self._render_until = max(monotonic(), self._render_until) + duration
            reference_pcm = converter.convert(part)
            self._reference.write(reference_pcm)
            try:
                await self._output.play_chunk(part)
            except BaseException:
                if converter is self._converter:
                    self._reference.finish_playback()
                raise

    async def finish_response(self) -> None:
        generation = self._reference.generation
        if self._converter is not None:
            self._reference.write(self._converter.finish())
        try:
            await self._output.finish_response()
        finally:
            if generation == self._reference.generation:
                self._reference.finish_playback()

    async def clear_buffer(self) -> None:
        self._interrupt_count += 1
        self._render_until = 0.0
        self._reference.finish_playback()
        await self._output.clear_buffer()


class _ReferenceConverter:
    def __init__(self, source_rate: int, channels: int, target_rate: int) -> None:
        self._source_rate = source_rate
        self._channels = channels
        self._target_rate = target_rate
        self._phase = 0
        self._previous: float = 0

    def validate_chunk(self, chunk: bytes) -> None:
        if len(chunk) % (_BYTES_PER_SAMPLE * self._channels):
            raise ValueError("PCM chunks must contain complete audio frames.")

    def convert(self, chunk: bytes) -> bytes:
        if not chunk or (
            self._source_rate == self._target_rate and self._channels == 1
        ):
            return chunk
        frames = np.frombuffer(chunk, dtype="<i2").reshape(-1, self._channels)
        mono = frames.mean(axis=1)
        if self._source_rate == self._target_rate:
            return mono.astype("<i2").tobytes()

        # Integer phase is measured in fractions of a source sample. A point
        # between chunks waits until its right-hand neighbour actually arrives.
        last = (len(mono) - 1) * self._target_rate
        positions = np.arange(self._phase, last + 1, self._source_rate)
        self._phase += (
            positions.size * self._source_rate - len(mono) * self._target_rate
        )
        samples = np.concatenate(([self._previous], mono))
        self._previous = mono[-1]
        index, fraction = np.divmod(positions, self._target_rate)
        left = samples[index + 1]
        right = samples[index + 1 + (fraction != 0)]
        result = left + (right - left) * fraction / self._target_rate
        return result.astype("<i2").tobytes()

    def finish(self) -> bytes:
        # At EOF, hold the last sample for any remaining fractional instants.
        count = max(0, -self._phase + self._source_rate - 1) // self._source_rate
        self._phase += count * self._source_rate
        return np.full(count, self._previous, dtype="<i2").tobytes()


class EchoCancellingInput(AudioInput, EchoPresence):
    def __init__(
        self,
        input_device: AudioInput,
        aligner: ReferenceAligner,
        canceller: EchoCanceller,
    ):
        self._input = input_device
        self._aligner = aligner
        self._canceller = canceller
        self._echo_confidence = 0.0
        self._reference_shifts = aligner.shifts

    @property
    def echo_confidence(self) -> float:
        return self._echo_confidence

    @property
    def sample_rate(self) -> int:
        return self._input.sample_rate

    @property
    def channels(self) -> int:
        return self._input.channels

    @property
    def frames_per_chunk(self) -> int:
        return self._input.frames_per_chunk

    @property
    def is_active(self) -> bool:
        return self._input.is_active

    async def start(self) -> None:
        self._canceller.reset()
        self._aligner.reset()
        self._echo_confidence = 0.0
        await self._input.start()

    async def stop(self) -> None:
        await self._input.stop()

    async def stream_chunks(self) -> AsyncIterator[bytes]:
        async for chunk in self._input.stream_chunks():
            far_end = self._aligner.read(chunk)
            if self._aligner.shifts != self._reference_shifts:
                self._reference_shifts = self._aligner.shifts
                self._canceller.reference_moved()
            cleaned = self._canceller.process(chunk, far_end)
            if cleaned:
                self._echo_confidence = self._aligner.residual_echo_confidence(cleaned)
                yield cleaned

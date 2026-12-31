import asyncio
import logging
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from queue import SimpleQueue
from time import monotonic
from typing import override
from uuid import uuid4

from harnessed import Plugin, PluginScope

from cara.audio import AudioFormat, AudioFrame, BufferedAudioInput, PlayoutClock
from cara.voice import START_RECORDING, ConversationAudio

from .mp3 import AudioBlock, write_mp3

logger = logging.getLogger(__name__)

_WAKE_SECONDS = 1.2


class ConversationRecording(Plugin):
    def __init__(self, directory: Path) -> None:
        super().__init__()
        self._directory = directory
        self._writers: dict[asyncio.Task[None], SimpleQueue[AudioBlock | None]] = {}

    @override
    async def setup(self, scope: PluginScope) -> None:
        scope.provide(START_RECORDING, self._start)
        scope.effect(self._wait_for_writers)

    def _start(self) -> ConversationAudio:
        timestamp = datetime.now(UTC).strftime("%Y-%m-%d_%H-%M-%SZ")
        path = self._directory / f"{timestamp}-{uuid4().hex[:8]}.mp3"
        blocks: SimpleQueue[AudioBlock | None] = SimpleQueue()
        writer = asyncio.create_task(_save(path, blocks), name="conversation-mp3")
        self._writers[writer] = blocks
        writer.add_done_callback(self._writers.pop)
        return _Recording(blocks, writer)

    async def _wait_for_writers(self) -> None:
        for blocks in self._writers.values():
            blocks.put(None)
        await asyncio.gather(*self._writers)


class _Recording:
    def __init__(
        self, blocks: SimpleQueue[AudioBlock | None], writer: asyncio.Task[None]
    ) -> None:
        self._blocks = blocks
        self._writer = writer
        self._last_sequence: dict[BufferedAudioInput, int] = {}

    def listen(
        self,
        microphone: BufferedAudioInput,
        *,
        from_sequence: int | None,
        max_echo_confidence: float,
    ) -> Callable[[AudioFrame], None]:
        frames = microphone.recent_frames()
        next_sequence = frames[-1].sequence + 1 if frames else 0
        now = monotonic()
        seconds = microphone.chunk_seconds
        first = not self._last_sequence
        self._last_sequence.setdefault(microphone, -1)

        def capture(frame: AudioFrame) -> None:
            if frame.sequence <= self._last_sequence[microphone]:
                return
            self._last_sequence[microphone] = frame.sequence
            start = now + (frame.sequence - next_sequence) * seconds
            block = AudioBlock(start, microphone.format, frame.pcm)
            self._append(block)

        if first and from_sequence is not None:
            earliest = from_sequence - round(_WAKE_SECONDS / seconds)
            for frame in frames:
                if (
                    earliest <= frame.sequence < from_sequence
                    and frame.echo_confidence < max_echo_confidence
                ):
                    capture(frame)
        return capture

    def reply(
        self, chunks: Sequence[bytes], audio_format: AudioFormat, clock: PlayoutClock
    ) -> None:
        width = audio_format.channels * audio_format.sample_width
        for span, pcm in zip(clock.played_spans(), chunks, strict=False):
            samples = round((span.end - span.start) * audio_format.sample_rate)
            if samples:
                block = AudioBlock(span.start, audio_format, pcm[: samples * width])
                self._append(block)

    def finish(self) -> None:
        self._blocks.put(None)

    def _append(self, block: AudioBlock) -> None:
        if not self._writer.done():
            self._blocks.put(block)


async def _save(path: Path, blocks: SimpleQueue[AudioBlock | None]) -> None:
    try:
        saved = await asyncio.to_thread(write_mp3, path, iter(blocks.get, None))
    except Exception:
        logger.exception("Could not save conversation to %s", path)
        return
    if saved:
        logger.info("Saved conversation to %s", path)

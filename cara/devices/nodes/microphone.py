import asyncio
from collections import deque
from collections.abc import AsyncIterator

from cara.audio import AudioInput, AudioOutputSettings, EchoPresence

from .link import NodeLink, NodeListener
from .protocol import MICROPHONE_FORMAT, MicrophoneFrame, NodeCapability
from .settings import NodeSpeakerSettings

_FRAMES_PER_CHUNK = 1_280
_MAX_BUFFERED_SECONDS = 2.0


class RemoteMicrophone(AudioInput, EchoPresence, NodeListener):
    def __init__(self, node_link: NodeLink) -> None:
        self._node_link = node_link
        frame_bytes = MICROPHONE_FORMAT.channels * MICROPHONE_FORMAT.sample_width
        self._chunk_bytes = _FRAMES_PER_CHUNK * frame_bytes
        self._chunk_seconds = _FRAMES_PER_CHUNK / MICROPHONE_FORMAT.sample_rate
        max_chunks = round(_MAX_BUFFERED_SECONDS / self._chunk_seconds)
        self._chunks: deque[MicrophoneFrame] = deque(maxlen=max_chunks)
        self._partial = bytearray()
        self._partial_echo_confidence = 0.0
        self._changed = asyncio.Event()
        self._echo_confidence = 0.0
        self._active = False

    @property
    def echo_confidence(self) -> float:
        return self._echo_confidence

    def cancels_echo_from(self, output: AudioOutputSettings) -> bool:
        return (
            isinstance(output, NodeSpeakerSettings)
            and output.name == self._node_link.node_id
        )

    @property
    def sample_rate(self) -> int:
        return MICROPHONE_FORMAT.sample_rate

    @property
    def channels(self) -> int:
        return MICROPHONE_FORMAT.channels

    @property
    def frames_per_chunk(self) -> int:
        return _FRAMES_PER_CHUNK

    @property
    def is_active(self) -> bool:
        return self._active

    async def device_name(self) -> str | None:
        return self._node_link.devices_in_use.microphone

    async def start(self) -> None:
        if self._active:
            return
        self._active = True
        self._node_link.listen(self)

    async def stop(self) -> None:
        if not self._active:
            return
        self._active = False
        self._node_link.unlisten(self)
        self._chunks.clear()
        self._partial.clear()
        self._changed.set()

    async def stream_chunks(self) -> AsyncIterator[bytes]:
        if not self._active:
            raise RuntimeError("Audio input is not active.")
        while (chunk := await self._next_chunk()) is not None:
            self._echo_confidence = chunk.echo_confidence
            yield chunk.pcm

    def node_connected(self) -> None:
        self._changed.set()

    def node_disconnected(self) -> None:
        self._partial.clear()
        self._partial_echo_confidence = 0.0
        self._changed.set()

    def microphone_frame(self, frame: MicrophoneFrame) -> None:
        self._partial.extend(frame.pcm)
        self._partial_echo_confidence = max(
            self._partial_echo_confidence, frame.echo_confidence
        )
        while len(self._partial) >= self._chunk_bytes:
            pcm = bytes(self._partial[: self._chunk_bytes])
            del self._partial[: self._chunk_bytes]
            chunk = MicrophoneFrame(pcm, self._partial_echo_confidence)
            self._chunks.append(chunk)
            if not self._partial:
                self._partial_echo_confidence = 0.0
        self._changed.set()

    async def _next_chunk(self) -> MicrophoneFrame | None:
        while self._active:
            if self._chunks:
                return self._chunks.popleft()
            self._changed.clear()
            if self._node_link.has(NodeCapability.MICROPHONE):
                await self._changed.wait()
                continue
            try:
                async with asyncio.timeout(self._chunk_seconds):
                    await self._changed.wait()
            except TimeoutError:
                return MicrophoneFrame(bytes(self._chunk_bytes))
        return None

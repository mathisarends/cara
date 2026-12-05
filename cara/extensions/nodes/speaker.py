import asyncio
from contextlib import AsyncExitStack, suppress

from cara.audio import AudioOutput, AudioOutputFactory, VolumeControl, clamp_volume

from .errors import NodeCapabilityError, NodeOfflineError
from .link import NodeLink, NodeListener
from .protocol import (
    NodeCapability,
    NodeMessage,
    SpeakerClear,
    SpeakerFinish,
    SpeakerFinished,
    SpeakerPlaying,
    SpeakerStart,
    SpeakerVolume,
)
from .settings import NodeSpeakerSettings

_FULL_VOLUME = 100


class RemoteSpeaker(AudioOutputFactory):
    """The speaker of a node, as one of the outputs Cara speaks through."""

    def __init__(self, settings: NodeSpeakerSettings, node_link: NodeLink) -> None:
        self._settings = settings
        self._node_link = node_link

    @property
    def settings(self) -> NodeSpeakerSettings:
        return self._settings

    async def open(self, resources: AsyncExitStack) -> AudioOutput:
        # Opening needs no connection: the node may come later, and speaking
        # through it while it is away fails that one playback.
        output = RemoteSpeakerOutput(self._node_link)
        self._node_link.listen(output)
        resources.callback(self._node_link.unlisten, output)
        return output


class RemoteSpeakerOutput(AudioOutput, VolumeControl, NodeListener):
    """Sends speech to a node, which buffers it and plays it in real time.

    The node reports when a response becomes audible and when it has played to
    its end, so Cara knows what the room heard although the audio left her
    earlier.
    """

    def __init__(self, node_link: NodeLink) -> None:
        self._node_link = node_link
        self._stream = 0
        self._playout: _Playout | None = None
        self._volume = _FULL_VOLUME

    @property
    def is_playing(self) -> bool:
        return self._playout is not None and self._playout.is_audible

    async def wait_for_playout(self) -> None:
        if self._playout is not None:
            await self._playout.wait_until_audible()

    async def start(self, *, sample_rate: int, channels: int) -> None:
        if self._node_link.is_connected and not self._node_link.has(
            NodeCapability.SPEAKER
        ):
            raise NodeCapabilityError(
                f"Node {self._node_link.node_id} has no speaker"
            )
        self._stream += 1
        self._playout = _Playout(self._stream)
        start = SpeakerStart(
            stream=self._stream,
            sample_rate=sample_rate,
            channels=channels,
            volume=self._volume,
        )
        await self._node_link.send(start)

    async def stop(self) -> None:
        await self.clear_buffer()

    async def play_chunk(self, chunk: bytes) -> None:
        if self._playout is None:
            raise RuntimeError("Audio output is not active.")
        await self._node_link.send_audio(chunk)

    async def finish_response(self) -> None:
        playout = self._playout
        if playout is None:
            return
        finish = SpeakerFinish(stream=playout.stream)
        await self._node_link.send(finish)
        await playout.wait_until_finished()

    async def clear_buffer(self) -> None:
        playout, self._playout = self._playout, None
        if playout is None:
            return
        playout.finish()
        # Clearing also runs during teardown, when the node may be gone.
        with suppress(NodeOfflineError):
            await self._node_link.send(SpeakerClear())

    async def get_volume(self) -> int:
        return self._volume

    async def set_volume(self, volume: int) -> None:
        self._volume = clamp_volume(volume)
        # The next response carries the volume to a node that is away now.
        with suppress(NodeOfflineError):
            await self._node_link.send(SpeakerVolume(volume=self._volume))

    def node_disconnected(self) -> None:
        if self._playout is not None:
            error = NodeOfflineError(
                f"Node {self._node_link.node_id} went away while it was speaking"
            )
            self._playout.fail(error)

    def node_message(self, message: NodeMessage) -> None:
        playout = self._playout
        if playout is None:
            return
        match message:
            case SpeakerPlaying(stream=stream) if stream == playout.stream:
                playout.become_audible()
            case SpeakerFinished(stream=stream) if stream == playout.stream:
                playout.finish()


class _Playout:
    """How far the node has come with playing one response."""

    def __init__(self, stream: int) -> None:
        self._stream = stream
        self._audible = asyncio.Event()
        self._finished = asyncio.Event()
        self._error: NodeOfflineError | None = None

    @property
    def stream(self) -> int:
        return self._stream

    @property
    def is_audible(self) -> bool:
        return self._audible.is_set() and not self._finished.is_set()

    def become_audible(self) -> None:
        self._audible.set()

    def finish(self) -> None:
        self._finished.set()

    def fail(self, error: NodeOfflineError) -> None:
        if not self._finished.is_set():
            self._error = error
            self._finished.set()

    async def wait_until_audible(self) -> None:
        await self._audible.wait()

    async def wait_until_finished(self) -> None:
        await self._finished.wait()
        if self._error is not None:
            raise self._error

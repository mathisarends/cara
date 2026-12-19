import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass

from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed
from websockets.frames import CloseCode

from cara.audio import (
    AudioInput,
    AudioOutput,
    AudioPlayer,
    EchoPresence,
    VolumeControl,
)

from .protocol import (
    Hello,
    HubMessage,
    MicrophoneFrame,
    NodeCapability,
    SpeakerClear,
    SpeakerFinish,
    SpeakerFinished,
    SpeakerPlaying,
    SpeakerStart,
    SpeakerVolume,
    encode_microphone_frame,
    parse_hub_message,
)

logger = logging.getLogger(__name__)

# WebSocket close code for a node whose own device failed.


@dataclass(frozen=True, slots=True)
class NodeDevices:
    """The devices a node brings to Cara; it lacks whatever is None.

    ``microphone`` delivers audio in the protocol's microphone format with the
    echo of ``speaker`` already cancelled; ``echo_presence`` reports how much
    remained.
    """

    microphone: AudioInput | None = None
    speaker: AudioOutput | None = None
    echo_presence: EchoPresence | None = None
    volume_control: VolumeControl | None = None


class NodeClient:
    """Joins this device's microphone and speaker to Cara and keeps them joined.

    ``url`` is the address of Cara's node hub, such as ``ws://cara:8765``.
    """

    def __init__(
        self, url: str, *, node_id: str, token: str, devices: NodeDevices
    ) -> None:
        self._url = f"{url.rstrip('/')}/nodes/{node_id}"
        self._token = token
        self._devices = devices

    async def run(self) -> None:
        """Serve Cara until cancelled, reconnecting whenever the connection drops.

        Raises when Cara turns the node away, as for a wrong token.
        """
        headers = {"Authorization": f"Bearer {self._token}"}
        async for connection in connect(self._url, additional_headers=headers):
            logger.info("Connected to Cara at %s", self._url)
            with contextlib.suppress(ConnectionClosed):
                await self._serve(connection)
            logger.info("Lost the connection to Cara; reconnecting")

    async def _serve(self, connection: ClientConnection) -> None:
        capabilities = set()
        if self._devices.microphone is not None:
            capabilities.add(NodeCapability.MICROPHONE)
        if self._devices.speaker is not None:
            capabilities.add(NodeCapability.SPEAKER)
        hello = Hello(capabilities=frozenset(capabilities))
        await connection.send(hello.model_dump_json())
        playback = _SpeakerPlayback(connection, self._devices)
        try:
            # A microphone that fails ends the node; a lost connection ends
            # only this round.
            async with asyncio.TaskGroup() as tasks:
                sending = tasks.create_task(self._send_microphone(connection))
                await self._receive(connection, playback)
                sending.cancel()
        finally:
            await playback.cancel()

    async def _send_microphone(self, connection: ClientConnection) -> None:
        microphone = self._devices.microphone
        if microphone is None:
            return
        echo_presence = self._devices.echo_presence
        await microphone.start()
        try:
            async for pcm in microphone.stream_chunks():
                echo_confidence = (
                    echo_presence.echo_confidence if echo_presence is not None else 0.0
                )
                frame = MicrophoneFrame(pcm, echo_confidence)
                await connection.send(encode_microphone_frame(frame))
        finally:
            await microphone.stop()

    async def _receive(
        self, connection: ClientConnection, playback: "_SpeakerPlayback"
    ) -> None:
        async for data in connection:
            if isinstance(data, bytes):
                playback.accept(data)
            else:
                message = parse_hub_message(data)
                await playback.handle(message)


class _SpeakerPlayback:
    """Plays what Cara sends to this node's speaker, one response at a time."""

    def __init__(self, connection: ClientConnection, devices: NodeDevices) -> None:
        self._connection = connection
        self._speaker = devices.speaker
        self._volume_control = devices.volume_control
        self._chunks: asyncio.Queue[bytes | None] | None = None
        self._playing: asyncio.Task[None] | None = None
        self._announcing: asyncio.Task[None] | None = None

    def accept(self, pcm: bytes) -> None:
        if self._chunks is not None:
            self._chunks.put_nowait(pcm)

    async def handle(self, message: HubMessage) -> None:
        match message:
            case SpeakerStart():
                await self._start(message)
            case SpeakerFinish():
                # Audio and its end arrive in order, so the end belongs to
                # whatever currently plays.
                if self._chunks is not None:
                    self._chunks.put_nowait(None)
            case SpeakerClear():
                await self.cancel()
            case SpeakerVolume(volume=volume):
                await self._set_volume(volume)

    async def cancel(self) -> None:
        self._chunks = None
        playing, self._playing = self._playing, None
        announcing, self._announcing = self._announcing, None
        tasks = [task for task in (playing, announcing) if task is not None]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _start(self, start: SpeakerStart) -> None:
        await self.cancel()
        speaker = self._speaker
        if speaker is None:
            logger.warning("Cara sent speech, but this node has no speaker")
            return
        await self._set_volume(start.volume)
        chunks: asyncio.Queue[bytes | None] = asyncio.Queue()
        self._chunks = chunks
        self._playing = asyncio.create_task(self._play(speaker, start, chunks))

    async def _play(
        self,
        speaker: AudioOutput,
        start: SpeakerStart,
        chunks: asyncio.Queue[bytes | None],
    ) -> None:
        def announce() -> None:
            self._announcing = asyncio.create_task(
                self._announce_playing(speaker, start.stream)
            )

        audio_player = AudioPlayer(speaker)
        try:
            await audio_player.stream(
                _until_end(chunks),
                sample_rate=start.sample_rate,
                channels=start.channels,
                on_first_chunk=announce,
            )
            finished = SpeakerFinished(stream=start.stream)
            await self._connection.send(finished.model_dump_json())
        except ConnectionClosed:
            pass
        except Exception:
            # Cara waits for the end of this response; a new connection tells
            # her that it will not come.
            logger.exception("Could not play Cara's speech")
            await self._connection.close(CloseCode.INTERNAL_ERROR, "speaker failed")

    async def _announce_playing(self, speaker: AudioOutput, stream: int) -> None:
        await speaker.wait_for_playout()
        playing = SpeakerPlaying(stream=stream)
        with contextlib.suppress(ConnectionClosed):
            await self._connection.send(playing.model_dump_json())

    async def _set_volume(self, volume: int) -> None:
        if self._volume_control is not None:
            await self._volume_control.set_volume(volume)


async def _until_end(chunks: asyncio.Queue[bytes | None]) -> AsyncIterator[bytes]:
    while (chunk := await chunks.get()) is not None:
        yield chunk

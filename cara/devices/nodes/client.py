from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass, field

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
from cara.devices import DeviceName, VideoSource

from .camera import CameraSharing
from .protocol import (
    CameraNext,
    CameraStart,
    CameraStop,
    DevicesInUse,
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

_DEVICE_CHECK_SECONDS = 2.0


@dataclass(frozen=True, slots=True)
class NodeDevices:
    microphone: AudioInput | None = None
    speaker: AudioOutput | None = None
    echo_presence: EchoPresence | None = None
    volume_control: VolumeControl | None = None
    cameras: Mapping[DeviceName, VideoSource[bytes]] = field(default_factory=dict)


class NodeClient:
    def __init__(
        self, url: str, *, node_id: str, token: str, devices: NodeDevices
    ) -> None:
        self._url = f"{url.rstrip('/')}/nodes/{node_id}"
        self._token = token
        self._devices = devices

    async def run(self) -> None:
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
        cameras = {
            name: camera.description for name, camera in self._devices.cameras.items()
        }
        hello = Hello(capabilities=frozenset(capabilities), cameras=cameras)
        omitted = set() if cameras else {"cameras"}
        await connection.send(hello.model_dump_json(exclude=omitted))
        playback = _SpeakerPlayback(connection, self._devices)
        sharing = CameraSharing(connection, self._devices.cameras)
        try:
            async with asyncio.TaskGroup() as tasks:
                sending = tasks.create_task(self._send_microphone(connection))
                announcing = tasks.create_task(self._announce_devices(connection))
                await self._receive(connection, playback, sharing)
                sending.cancel()
                announcing.cancel()
        except* ConnectionClosed:
            pass
        finally:
            await sharing.close()
            await playback.cancel()

    async def _announce_devices(self, connection: ClientConnection) -> None:
        announced = DevicesInUse()
        while True:
            in_use = await self._devices_in_use()
            if in_use != announced:
                await connection.send(in_use.model_dump_json())
                announced = in_use
            await asyncio.sleep(_DEVICE_CHECK_SECONDS)

    async def _devices_in_use(self) -> DevicesInUse:
        microphone, speaker = self._devices.microphone, self._devices.speaker
        return DevicesInUse(
            microphone=await microphone.device_name() if microphone else None,
            speaker=await speaker.device_name() if speaker else None,
        )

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
        self,
        connection: ClientConnection,
        playback: _SpeakerPlayback,
        sharing: CameraSharing,
    ) -> None:
        async for data in connection:
            if isinstance(data, bytes):
                playback.accept(data)
            else:
                message = parse_hub_message(data)
                match message:
                    case CameraStart() | CameraNext() | CameraStop():
                        await sharing.handle(message)
                    case _:
                        await playback.handle(message)


class _SpeakerPlayback:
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

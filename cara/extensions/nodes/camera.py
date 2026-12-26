import asyncio
import logging
from base64 import b64decode, b64encode
from collections.abc import AsyncGenerator, Mapping
from contextlib import aclosing, suppress
from dataclasses import dataclass
from functools import partial
from uuid import UUID, uuid4

from websockets.asyncio.client import ClientConnection
from websockets.exceptions import ConnectionClosed

from cara.devices import DeviceName
from cara.video import VideoSource

from .errors import NodeOfflineError
from .link import NodeLink, NodeListener
from .protocol import (
    CameraClosed,
    CameraFrame,
    CameraNext,
    CameraStart,
    CameraStop,
    NodeMessage,
)

logger = logging.getLogger(__name__)

_IDLE_SECONDS = 5
_FRAME_TIMEOUT_SECONDS = 12


@dataclass(frozen=True, slots=True)
class _Capture:
    requested: asyncio.Event
    task: asyncio.Task[None]


class CameraSharing:
    def __init__(
        self,
        connection: ClientConnection,
        cameras: Mapping[DeviceName, VideoSource[bytes]],
    ) -> None:
        self._connection = connection
        self._cameras = cameras
        self._active: dict[UUID, _Capture] = {}

    async def handle(self, message: CameraStart | CameraNext | CameraStop) -> None:
        stream = message.stream
        capture = self._active.get(stream)
        match message:
            case CameraStart(camera=name) if capture is None:
                camera = self._cameras.get(name)
                if camera is None:
                    await self._closed(stream)
                    return
                requested = asyncio.Event()
                task = asyncio.create_task(self._send(camera, stream, requested))
                self._active[stream] = _Capture(requested, task)
                task.add_done_callback(lambda _: self._active.pop(stream, None))
            case CameraNext() if capture is not None:
                capture.requested.set()
            case CameraStop() if capture is not None:
                capture.task.cancel()

    async def close(self) -> None:
        tasks = [capture.task for capture in self._active.values()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _send(
        self, camera: VideoSource[bytes], stream: UUID, requested: asyncio.Event
    ) -> None:
        try:
            async with aclosing(camera.frames()) as frames:
                async for jpeg in frames:
                    encoded = b64encode(jpeg).decode("ascii")
                    frame = CameraFrame(stream=stream, jpeg=encoded)
                    await self._connection.send(frame.model_dump_json())
                    async with asyncio.timeout(_IDLE_SECONDS):
                        await requested.wait()
                    requested.clear()
        except (ConnectionClosed, TimeoutError):
            pass
        except Exception:
            logger.exception("Could not share the node camera")
        finally:
            await self._closed(stream)

    async def _closed(self, stream: UUID) -> None:
        closed = CameraClosed(stream=stream)
        with suppress(ConnectionClosed):
            await self._connection.send(closed.model_dump_json())


def remote_cameras(node_link: NodeLink) -> dict[DeviceName, VideoSource[bytes]]:
    cameras = {}
    for name, description in node_link.cameras.items():
        frames = partial(_remote_frames, node_link, name)
        cameras[name] = VideoSource(frames, description)
    return cameras


def _remote_frames(node_link: NodeLink, name: DeviceName) -> AsyncGenerator[bytes]:
    camera = _RemoteCamera(node_link, name)
    return camera.frames()


class _RemoteCamera(NodeListener):
    def __init__(self, node_link: NodeLink, name: DeviceName) -> None:
        self._node_link = node_link
        self._name = name
        self._stream = uuid4()
        self._pictures: asyncio.Queue[str | None] = asyncio.Queue(maxsize=1)

    async def frames(self) -> AsyncGenerator[bytes]:
        start = CameraStart(stream=self._stream, camera=self._name)
        request = CameraNext(stream=self._stream)
        self._node_link.listen(self)
        try:
            await self._node_link.send(start)
            while True:
                async with asyncio.timeout(_FRAME_TIMEOUT_SECONDS):
                    picture = await self._pictures.get()
                if picture is None:
                    break
                yield b64decode(picture, validate=True)
                await self._node_link.send(request)
        except NodeOfflineError:
            return
        finally:
            self._node_link.unlisten(self)
            stop = CameraStop(stream=self._stream)
            with suppress(NodeOfflineError):
                await self._node_link.send(stop)

    def node_disconnected(self) -> None:
        if self._pictures.full():
            self._pictures.get_nowait()
        self._pictures.put_nowait(None)

    def node_message(self, message: NodeMessage) -> None:
        match message:
            case CameraFrame(stream=stream, jpeg=jpeg) if stream == self._stream:
                if not self._pictures.full():
                    self._pictures.put_nowait(jpeg)
            case CameraClosed(stream=stream) if stream == self._stream:
                self.node_disconnected()

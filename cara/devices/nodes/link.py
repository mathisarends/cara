import asyncio
import logging
from collections.abc import Mapping
from contextlib import suppress

from pydantic import ValidationError
from websockets.asyncio.server import ServerConnection
from websockets.exceptions import ConnectionClosed
from websockets.frames import CloseCode

from cara.devices import DeviceName

from .errors import NodeOfflineError
from .protocol import (
    DevicesInUse,
    Hello,
    HubMessage,
    MicrophoneFrame,
    NodeCapability,
    NodeMessage,
    decode_microphone_frame,
    parse_node_message,
)

logger = logging.getLogger(__name__)


_HELLO_TIMEOUT_SECONDS = 5.0


class NodeListener:
    def node_connected(self) -> None:
        pass

    def node_disconnected(self) -> None:
        pass

    def microphone_frame(self, frame: MicrophoneFrame) -> None:
        pass

    def node_message(self, message: NodeMessage) -> None:
        pass


class NodeLink:
    def __init__(self, node_id: str) -> None:
        self._node_id = node_id
        self._connection: ServerConnection | None = None
        self._capabilities: frozenset[NodeCapability] = frozenset()
        self._cameras: Mapping[DeviceName, str] = {}
        self._devices_in_use = DevicesInUse()
        self._listeners: list[NodeListener] = []
        self._replaced: set[asyncio.Task[None]] = set()

    @property
    def node_id(self) -> str:
        return self._node_id

    @property
    def is_connected(self) -> bool:
        return self._connection is not None

    @property
    def cameras(self) -> Mapping[DeviceName, str]:
        return self._cameras

    @property
    def devices_in_use(self) -> DevicesInUse:
        return self._devices_in_use

    def has(self, capability: NodeCapability) -> bool:
        return capability in self._capabilities

    def listen(self, listener: NodeListener) -> None:
        self._listeners.append(listener)

    def unlisten(self, listener: NodeListener) -> None:
        self._listeners.remove(listener)

    async def send(self, message: HubMessage) -> None:
        payload = message.model_dump_json()
        await self._send(payload)

    async def send_audio(self, pcm: bytes) -> None:
        await self._send(pcm)

    async def serve(self, connection: ServerConnection) -> None:
        hello = await _receive_hello(connection)
        if hello is None:
            logger.warning("Node %s did not introduce itself", self._node_id)
            await connection.close(CloseCode.POLICY_VIOLATION, "expected hello")
            return
        previous = self._connection
        if previous is not None:
            self._release(previous)
            closing = asyncio.create_task(
                previous.close(CloseCode.NORMAL_CLOSURE, "replaced by a new connection")
            )
            self._replaced.add(closing)
            closing.add_done_callback(self._replaced.discard)
        self._connection = connection
        self._capabilities = hello.capabilities
        self._cameras = hello.cameras
        capabilities = ", ".join(sorted(hello.capabilities)) or "no devices"
        logger.info("Node %s connected with %s", self._node_id, capabilities)
        for listener in self._listeners:
            listener.node_connected()
        with suppress(ConnectionClosed):
            try:
                await self._receive(connection)
            finally:
                self._release(connection)

    async def _receive(self, connection: ServerConnection) -> None:
        async for data in connection:
            try:
                self._dispatch(data)
            except ValueError as error:
                logger.warning(
                    "Node %s sent a malformed message: %s", self._node_id, error
                )
                await connection.close(CloseCode.POLICY_VIOLATION, "malformed message")
                return

    def _dispatch(self, data: str | bytes) -> None:
        if isinstance(data, bytes):
            frame = decode_microphone_frame(data)
            for listener in self._listeners:
                listener.microphone_frame(frame)
            return
        message = parse_node_message(data)
        if isinstance(message, DevicesInUse):
            self._devices_in_use = message
            logger.info(
                "Node %s now uses microphone %s and speaker %s",
                self._node_id,
                message.microphone,
                message.speaker,
            )
        for listener in self._listeners:
            listener.node_message(message)

    def _release(self, connection: ServerConnection) -> None:
        if self._connection is not connection:
            return
        self._connection = None
        self._capabilities = frozenset()
        self._cameras = {}
        self._devices_in_use = DevicesInUse()
        logger.info("Node %s disconnected", self._node_id)
        for listener in self._listeners:
            listener.node_disconnected()

    async def _send(self, payload: str | bytes) -> None:
        connection = self._connection
        if connection is None:
            raise NodeOfflineError(f"Node {self._node_id} is not connected")
        try:
            await connection.send(payload)
        except ConnectionClosed as error:
            raise NodeOfflineError(
                f"Node {self._node_id} lost its connection"
            ) from error


async def _receive_hello(connection: ServerConnection) -> Hello | None:
    try:
        async with asyncio.timeout(_HELLO_TIMEOUT_SECONDS):
            data = await connection.recv()
    except (TimeoutError, ConnectionClosed):
        return None
    if not isinstance(data, str):
        return None
    try:
        message = parse_node_message(data)
    except ValidationError:
        return None
    if not isinstance(message, Hello):
        return None
    return message

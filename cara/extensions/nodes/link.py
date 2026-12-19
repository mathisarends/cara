import asyncio
import logging
from contextlib import suppress

from pydantic import ValidationError
from websockets.asyncio.server import ServerConnection
from websockets.exceptions import ConnectionClosed
from websockets.frames import CloseCode

from .errors import NodeOfflineError
from .protocol import (
    Hello,
    HubMessage,
    MicrophoneFrame,
    NodeCapability,
    NodeMessage,
    decode_microphone_frame,
    parse_node_message,
)

logger = logging.getLogger(__name__)


class NodeListener:
    """What a remote device does when its node connects, sends or goes away.

    The link calls these on the event loop; a device overrides what it needs.
    """

    def node_connected(self) -> None:
        """The node is reachable from now on."""

    def node_disconnected(self) -> None:
        """The node is gone until it connects again."""

    def microphone_frame(self, frame: MicrophoneFrame) -> None:
        """The node captured ``frame`` on its microphone."""

    def node_message(self, message: NodeMessage) -> None:
        """The node reported ``message`` about one of its devices."""


class NodeLink:
    """Cara's end of the connection to one node, connected or not.

    Remote devices hold the link from startup and learn through it when their
    node comes and goes, so a node may connect long after Cara started and
    return after an outage.
    """

    def __init__(self, node_id: str) -> None:
        self._node_id = node_id
        self._connection: ServerConnection | None = None
        self._capabilities: frozenset[NodeCapability] = frozenset()
        self._listeners: list[NodeListener] = []
        self._replaced: set[asyncio.Task[None]] = set()

    @property
    def node_id(self) -> str:
        return self._node_id

    @property
    def is_connected(self) -> bool:
        return self._connection is not None

    def has(self, capability: NodeCapability) -> bool:
        """Whether the connected node brings ``capability``; never while offline."""
        return capability in self._capabilities

    def listen(self, listener: NodeListener) -> None:
        self._listeners.append(listener)

    def unlisten(self, listener: NodeListener) -> None:
        self._listeners.remove(listener)

    async def send(self, message: HubMessage) -> None:
        """Send ``message`` to the node. Raises ``NodeOfflineError`` while offline."""
        payload = message.model_dump_json()
        await self._send(payload)

    async def send_audio(self, pcm: bytes) -> None:
        """Send speech to the node. Raises ``NodeOfflineError`` while offline."""
        await self._send(pcm)

    async def serve(self, connection: ServerConnection) -> None:
        """Take over ``connection`` for this node and serve it until it closes."""
        hello = await _receive_hello(connection)
        if hello is None:
            logger.warning("Node %s did not introduce itself", self._node_id)
            await connection.close(CloseCode.POLICY_VIOLATION, "expected hello")
            return
        previous = self._connection
        if previous is not None:
            # A node that lost its network reconnects before the old
            # connection times out. Closing a dead connection takes until its
            # timeout, which the new one must not wait for.
            self._release(previous)
            closing = asyncio.create_task(
                previous.close(CloseCode.NORMAL_CLOSURE, "replaced by a new connection")
            )
            self._replaced.add(closing)
            closing.add_done_callback(self._replaced.discard)
        self._connection = connection
        self._capabilities = hello.capabilities
        capabilities = ", ".join(sorted(hello.capabilities)) or "no devices"
        logger.info("Node %s connected with %s", self._node_id, capabilities)
        for listener in self._listeners:
            listener.node_connected()
        # A network failure ends the connection like a regular close.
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
                # Covers pydantic's ValidationError too.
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
        for listener in self._listeners:
            listener.node_message(message)

    def _release(self, connection: ServerConnection) -> None:
        if self._connection is not connection:
            return
        self._connection = None
        self._capabilities = frozenset()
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


_HELLO_TIMEOUT_SECONDS = 5.0
# WebSocket close codes: a replaced connection ends normally, a node that
# does not follow the protocol violates the policy.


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

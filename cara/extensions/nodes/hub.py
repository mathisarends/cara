import hmac
import logging
from http import HTTPStatus
from types import TracebackType
from typing import Self

from websockets.asyncio.server import Server, ServerConnection, serve
from websockets.http11 import Request, Response

from .link import NodeLink
from .settings import NodeSettings

logger = logging.getLogger(__name__)

_PATH_PREFIX = "/nodes/"
_BEARER = "Bearer "


class NodeHub:
    """Accepts the connections of Cara's nodes and hands each to its link.

    Every node listed in the settings has a link from the start. A node
    connects to ``/nodes/<name>`` with its token as bearer authorization; an
    unknown name or a wrong token is turned away before a WebSocket opens.
    """

    def __init__(self, settings: NodeSettings) -> None:
        self._settings = settings
        self._links = {node_id: NodeLink(node_id) for node_id in settings.tokens}
        self._server: Server | None = None

    async def __aenter__(self) -> Self:
        self._server = await serve(
            self._serve,
            self._settings.host,
            self._settings.port,
            process_request=self._authorize,
        )
        logger.info(
            "Listening for nodes on %s:%d", self._settings.host, self.port
        )
        return self

    async def __aexit__(
        self,
        _exc_type: type[BaseException] | None,
        _exc_value: BaseException | None,
        _traceback: TracebackType | None,
    ) -> None:
        server, self._server = self._server, None
        if server is not None:
            server.close()
            await server.wait_closed()

    @property
    def port(self) -> int:
        """The port the hub listens on, which the system picks for port 0."""
        if self._server is None:
            return self._settings.port
        listening_socket = self._server.sockets[0]
        return listening_socket.getsockname()[1]

    def link(self, node_id: str) -> NodeLink:
        """The link of the node called ``node_id``. Raises ``KeyError`` if unlisted."""
        return self._links[node_id]

    def _authorize(
        self, connection: ServerConnection, request: Request
    ) -> Response | None:
        node_id = _node_id(request.path)
        token = self._settings.tokens.get(node_id) if node_id is not None else None
        authorization = request.headers.get("Authorization", "")
        presented = authorization.removeprefix(_BEARER)
        if (
            token is None
            or not authorization.startswith(_BEARER)
            or not _same_token(token.get_secret_value(), presented)
        ):
            logger.warning("Turned away a connection to %s", request.path)
            return connection.respond(
                HTTPStatus.UNAUTHORIZED, "Unknown node or wrong token\n"
            )
        return None

    async def _serve(self, connection: ServerConnection) -> None:
        request = connection.request
        node_id = _node_id(request.path) if request is not None else None
        if node_id is None:
            return
        node_link = self._links[node_id]
        await node_link.serve(connection)


def _node_id(path: str) -> str | None:
    if not path.startswith(_PATH_PREFIX):
        return None
    return path.removeprefix(_PATH_PREFIX) or None


def _same_token(expected: str, presented: str) -> bool:
    return hmac.compare_digest(expected.encode(), presented.encode())

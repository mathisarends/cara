import asyncio
import itertools
import logging
import shutil
from collections.abc import Coroutine
from typing import Any, Protocol

from pydantic import BaseModel, JsonValue, ValidationError

from .errors import CodexError
from .protocol import (
    Capabilities,
    ClientInfo,
    ClientRequest,
    ErrorReply,
    ErrorResponse,
    IncomingMessage,
    Initialize,
    OtherNotification,
    OtherRequest,
    OutgoingNotification,
    OutgoingRequest,
    Reply,
    RequestId,
    Response,
    RpcError,
    ThreadNotification,
    ThreadRequest,
    read_message,
)

logger = logging.getLogger(__name__)

# A notification can carry a whole diff or command output on one line.
_LINE_LIMIT_BYTES = 64 * 1024 * 1024
_CLIENT_INFO = ClientInfo(name="cara", title="Cara", version="1")
_SERVER_ERROR = -32000
_STOP_TIMEOUT_SECONDS = 5.0


class ThreadListener(Protocol):
    """Receive what the app-server sends about one thread."""

    def notify(self, notification: ThreadNotification) -> None: ...

    async def answer(self, request: ThreadRequest) -> BaseModel:
        """Answer a request of the server; raise ``CodexError`` to reject it."""
        ...

    def disconnect(self, error: CodexError) -> None: ...


class CodexAppServer:
    """One ``codex app-server`` process that all of Cara's tasks share.

    It speaks JSON-RPC over stdio. The process starts with the first request
    and starts again after it stopped. Notifications and server requests go
    to the listener of their thread. ``close`` stops the process.
    """

    def __init__(self, command: str) -> None:
        self._command = command
        self._process: asyncio.subprocess.Process | None = None
        self._starting = asyncio.Lock()
        self._writing = asyncio.Lock()
        self._request_ids = itertools.count(1)
        self._pending: dict[int, asyncio.Future[dict[str, JsonValue]]] = {}
        self._listeners: dict[str, ThreadListener] = {}
        self._background: set[asyncio.Task[None]] = set()

    async def request[R: BaseModel](
        self, request: ClientRequest, response: type[R]
    ) -> R:
        """Send ``request`` and read its result as ``response``.

        Raises ``CodexError`` when Codex answers with an error.
        """
        await self._start()
        result = await self._call(request)
        return response.model_validate(result)

    def listen(self, thread_id: str, listener: ThreadListener) -> None:
        self._listeners[thread_id] = listener

    def unlisten(self, thread_id: str) -> None:
        self._listeners.pop(thread_id, None)

    async def close(self) -> None:
        process = self._process
        self._process = None
        if process is not None:
            await _stop(process)
        for task in self._background:
            task.cancel()
        await asyncio.gather(*self._background, return_exceptions=True)

    async def _start(self) -> None:
        async with self._starting:
            if self._process is not None and self._process.returncode is None:
                return
            executable = shutil.which(self._command)
            if executable is None:
                raise CodexError(f"The Codex CLI {self._command!r} is not installed")
            process = await asyncio.create_subprocess_exec(
                executable,
                "app-server",
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                limit=_LINE_LIMIT_BYTES,
            )
            self._process = process
            self._spawn(self._read(process))
            self._spawn(self._log_errors(process))
            try:
                capabilities = Capabilities(experimental_api=True)
                initialize = Initialize(
                    client_info=_CLIENT_INFO, capabilities=capabilities
                )
                await self._call(initialize)
                initialized = OutgoingNotification(method="initialized")
                await self._send(initialized)
            except BaseException:
                self._process = None
                await _stop(process)
                raise

    async def _call(self, request: ClientRequest) -> dict[str, JsonValue]:
        request_id = next(self._request_ids)
        result = asyncio.get_running_loop().create_future()
        self._pending[request_id] = result
        try:
            params = request.model_dump(mode="json", exclude_none=True)
            message = OutgoingRequest(
                id=request_id, method=request.METHOD, params=params
            )
            await self._send(message)
            return await result
        finally:
            self._pending.pop(request_id, None)

    async def _send(self, message: BaseModel) -> None:
        process = self._process
        if process is None or process.stdin is None:
            raise CodexError("The Codex app-server is not running")
        line = message.model_dump_json() + "\n"
        async with self._writing:
            try:
                process.stdin.write(line.encode())
                await process.stdin.drain()
            except (BrokenPipeError, ConnectionResetError) as error:
                raise CodexError("The Codex app-server stopped") from error

    async def _read(self, process: asyncio.subprocess.Process) -> None:
        assert process.stdout is not None
        try:
            async for line in process.stdout:
                if not line.strip():
                    continue
                try:
                    message = read_message(line)
                except ValidationError:
                    logger.warning("Ignoring a message from Codex: %s", line[:500])
                    continue
                self._dispatch(message)
        finally:
            stopped = CodexError("The Codex app-server stopped")
            for pending in self._pending.values():
                if not pending.done():
                    pending.set_exception(stopped)
            for listener in list(self._listeners.values()):
                listener.disconnect(stopped)

    def _dispatch(self, message: IncomingMessage) -> None:
        match message:
            case Response(id=request_id, result=result):
                self._settle(request_id, result or {})
            case ErrorResponse(id=request_id, error=RpcError(message=text)):
                self._settle(request_id, CodexError(text))
            case ThreadNotification(params=params):
                listener = self._listeners.get(params.thread_id)
                if listener is not None:
                    listener.notify(message)
            case ThreadRequest():
                self._spawn(self._answer(message))
            case OtherRequest(id=request_id, method=method):
                rejection = CodexError(f"Cara does not support {method}")
                self._spawn(self._reply(request_id, rejection))
            case OtherNotification():
                pass

    def _settle(
        self, request_id: int, outcome: dict[str, JsonValue] | CodexError
    ) -> None:
        pending = self._pending.get(request_id)
        if pending is None or pending.done():
            return
        if isinstance(outcome, CodexError):
            pending.set_exception(outcome)
        else:
            pending.set_result(outcome)

    async def _answer(self, request: ThreadRequest) -> None:
        listener = self._listeners.get(request.params.thread_id)
        try:
            if listener is None:
                raise CodexError(f"No task can answer {request.method}")
            outcome: BaseModel | CodexError = await listener.answer(request)
        except CodexError as error:
            outcome = error
        except Exception:
            # Codex waits for every answer, so a failure must still reply.
            logger.exception("Answering %s from Codex failed", request.method)
            outcome = CodexError(f"Cara could not answer {request.method}")
        await self._reply(request.id, outcome)

    async def _reply(
        self, request_id: RequestId, outcome: BaseModel | CodexError
    ) -> None:
        if isinstance(outcome, CodexError):
            error = RpcError(code=_SERVER_ERROR, message=str(outcome))
            reply: BaseModel = ErrorReply(id=request_id, error=error)
        else:
            result = outcome.model_dump(mode="json")
            reply = Reply(id=request_id, result=result)
        try:
            await self._send(reply)
        except CodexError:
            logger.warning("Codex stopped before Cara answered request %s", request_id)

    async def _log_errors(self, process: asyncio.subprocess.Process) -> None:
        assert process.stderr is not None
        async for line in process.stderr:
            logger.debug("codex: %s", line.decode(errors="replace").rstrip())

    def _spawn(self, work: Coroutine[Any, Any, None]) -> None:
        task = asyncio.create_task(work)
        self._background.add(task)
        task.add_done_callback(self._background.discard)


async def _stop(process: asyncio.subprocess.Process) -> None:
    # The app-server ends once its input closes.
    if process.stdin is not None:
        process.stdin.close()
    try:
        async with asyncio.timeout(_STOP_TIMEOUT_SECONDS):
            await process.wait()
    except TimeoutError:
        process.kill()
        await process.wait()

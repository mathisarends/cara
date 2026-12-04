import asyncio
import itertools
import json
import logging
import shutil
from collections.abc import Coroutine
from typing import Any, Protocol

from .errors import CodexError

logger = logging.getLogger(__name__)

type JsonObject = dict[str, Any]

# A notification can carry a whole diff or command output on one line.
_LINE_LIMIT_BYTES = 64 * 1024 * 1024
_CLIENT_INFO = {"name": "cara", "title": "Cara", "version": "1"}
# Dynamic tools such as ask_user are part of the experimental API.
_CAPABILITIES = {"experimentalApi": True}
_SERVER_ERROR = -32000
_STOP_TIMEOUT_SECONDS = 5.0


class ThreadListener(Protocol):
    """Receive what the app-server sends about one thread."""

    def notify(self, method: str, params: JsonObject) -> None: ...

    async def answer(self, method: str, params: JsonObject) -> JsonObject:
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
        self._pending: dict[int, asyncio.Future[JsonObject]] = {}
        self._listeners: dict[str, ThreadListener] = {}
        self._background: set[asyncio.Task[None]] = set()

    async def request(self, method: str, params: JsonObject) -> JsonObject:
        """Send a request and return its result; raises ``CodexError`` for an error."""
        await self._start()
        return await self._call(method, params)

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
                initialize = {"clientInfo": _CLIENT_INFO, "capabilities": _CAPABILITIES}
                await self._call("initialize", initialize)
                await self._send({"method": "initialized"})
            except BaseException:
                self._process = None
                await _stop(process)
                raise

    async def _call(self, method: str, params: JsonObject) -> JsonObject:
        request_id = next(self._request_ids)
        result = asyncio.get_running_loop().create_future()
        self._pending[request_id] = result
        try:
            message = {"id": request_id, "method": method, "params": params}
            await self._send(message)
            return await result
        finally:
            self._pending.pop(request_id, None)

    async def _send(self, message: JsonObject) -> None:
        process = self._process
        if process is None or process.stdin is None:
            raise CodexError("The Codex app-server is not running")
        line = json.dumps(message) + "\n"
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
                if line.strip():
                    message = json.loads(line)
                    self._dispatch(message)
        finally:
            stopped = CodexError("The Codex app-server stopped")
            for pending in self._pending.values():
                if not pending.done():
                    pending.set_exception(stopped)
            for listener in list(self._listeners.values()):
                listener.disconnect(stopped)

    def _dispatch(self, message: JsonObject) -> None:
        match message:
            case {"id": request_id, "method": str(method)}:
                params = message.get("params") or {}
                self._spawn(self._answer(request_id, method, params))
            case {"method": str(method)}:
                params = message.get("params") or {}
                listener = self._listeners.get(params.get("threadId", ""))
                if listener is not None:
                    listener.notify(method, params)
            case {"id": int(request_id), "error": error}:
                pending = self._pending.get(request_id)
                if pending is not None and not pending.done():
                    pending.set_exception(CodexError(error.get("message", str(error))))
            case {"id": int(request_id)}:
                pending = self._pending.get(request_id)
                if pending is not None and not pending.done():
                    pending.set_result(message.get("result") or {})
            case _:
                logger.warning("Ignoring a message from Codex: %s", message)

    async def _answer(
        self, request_id: object, method: str, params: JsonObject
    ) -> None:
        listener = self._listeners.get(params.get("threadId", ""))
        try:
            if listener is None:
                raise CodexError(f"No task can answer {method}")
            result = await listener.answer(method, params)
            reply: JsonObject = {"id": request_id, "result": result}
        except CodexError as error:
            reply = {"id": request_id, "error": _error(str(error))}
        except Exception:
            # Codex waits for every answer, so a failure must still reply.
            logger.exception("Answering %s from Codex failed", method)
            reply = {
                "id": request_id,
                "error": _error(f"Cara could not answer {method}"),
            }
        try:
            await self._send(reply)
        except CodexError:
            logger.warning("Codex stopped before Cara answered %s", method)

    async def _log_errors(self, process: asyncio.subprocess.Process) -> None:
        assert process.stderr is not None
        async for line in process.stderr:
            logger.debug("codex: %s", line.decode(errors="replace").rstrip())

    def _spawn(self, work: Coroutine[Any, Any, None]) -> None:
        task = asyncio.create_task(work)
        self._background.add(task)
        task.add_done_callback(self._background.discard)


def _error(message: str) -> JsonObject:
    return {"code": _SERVER_ERROR, "message": message}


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

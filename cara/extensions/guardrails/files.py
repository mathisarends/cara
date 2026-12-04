import hashlib
import os
from pathlib import PurePath

from harnessed import Plugin, PluginScope, hook, needs
from harnessed.hooks import ExecuteTool
from harnessed.kernel import Next
from harnessed.models import ToolResult, ToolStatus
from harnessed.plugins import Filesystem
from harnessed.tools.workspace import FileSystemBackend


class ReadBeforeOverwrite(Plugin, slot="read_before_overwrite"):
    """Let write_file replace a file only after Cara read all of it, unchanged since.

    Replacing a whole file from memory loses what changed meanwhile or what
    she never saw. A targeted edit needs no earlier read: its old text must
    still match. Creating a new file is always allowed. What she read counts
    for the conversation it was read in.
    """

    _files = needs(FileSystemBackend)

    async def setup(self, scope: PluginScope) -> None:
        # Digests of the files read completely, by normalized relative path.
        self._read_digests: dict[PurePath, str] = {}

    @hook(ExecuteTool)
    async def guard(self, event: ExecuteTool, next_: Next[ToolResult]) -> ToolResult:
        if event.matches(Filesystem.read_file):
            result = await next_()
            await self._remember_read(event, result)
            return result
        if event.matches(Filesystem.write_file):
            return await self._overwrite(event, next_)
        if event.matches(Filesystem.edit):
            result = await next_()
            await self._remember_change(event, result)
            return result
        return await next_()

    async def _remember_read(self, event: ExecuteTool, result: ToolResult) -> None:
        if result.status != ToolStatus.OK or event.call.arguments.get("offset", 0):
            return
        path = _path(event)
        text = await self._files.read(path)
        # The read was complete when it returned the whole file unshortened.
        if result.text == text:
            self._read_digests[path] = _digest(text)

    async def _overwrite(
        self, event: ExecuteTool, next_: Next[ToolResult]
    ) -> ToolResult:
        path = _path(event)
        if await self._files.exists(path):
            current = await self._files.read(path)
            if self._read_digests.get(path) != _digest(current):
                return ToolResult.denied(
                    f"Read all of {path.as_posix()} with read_file before you "
                    "replace it, or change part of it with edit."
                )
        result = await next_()
        if result.status == ToolStatus.OK:
            self._read_digests[path] = _digest(event.call.arguments["text"])
        return result

    async def _remember_change(self, event: ExecuteTool, result: ToolResult) -> None:
        path = _path(event)
        if result.status != ToolStatus.OK or path not in self._read_digests:
            return
        text = await self._files.read(path)
        self._read_digests[path] = _digest(text)


def _path(event: ExecuteTool) -> PurePath:
    # Arguments were validated against the tool's schema before execution.
    relative = event.call.arguments["path"]
    return PurePath(os.path.normpath(relative))


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()

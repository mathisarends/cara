import asyncio
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from harnessed.tools import ToolError
from harnessed.tools.workspace import LocalFileSystem

from .entries import MemoryEntries
from .workspace import WorkspaceFile

type MemoryAction = Literal["add", "patch", "remove"]

_MISSING_ARGUMENTS = {
    "add": "add needs content.",
    "patch": "patch needs old_text and content.",
    "remove": "remove needs old_text.",
}


@dataclass(frozen=True, slots=True)
class MemoryEdit:
    file: WorkspaceFile
    # The entry replaced or removed; ``None`` for an added one.
    before: str | None
    # The entry added or patched in; ``None`` for a removed one. Both are
    # ``None`` when the file already held an added entry.
    after: str | None
    # The whole file after the edit, and how much of its budget it uses.
    text: str
    usage: str


class MemoryNotes:
    """The memory files that Cara and her nightly dream change entry by entry.

    Every change reads the file as it is now, checks it with
    ``MemoryEntries`` and writes it back under one lock, so a dream and a
    conversation never overwrite each other's changes. ``workspace`` must be
    the root that holds the memory files.
    """

    def __init__(self, workspace: Path) -> None:
        self._workspace_files = LocalFileSystem(workspace)
        self._lock = asyncio.Lock()

    async def change(
        self,
        action: MemoryAction,
        file: WorkspaceFile,
        *,
        content: str | None = None,
        old_text: str | None = None,
    ) -> MemoryEdit:
        """Apply one change; a ``ToolError`` explains a change that breaks a rule."""
        async with self._lock:
            text = await self.read(file)
            entries = MemoryEntries(file, text)
            match action:
                case "add" if content is not None:
                    entry_change = entries.add(content)
                case "patch" if old_text is not None and content is not None:
                    entry_change = entries.patch(old_text, content)
                case "remove" if old_text is not None:
                    entry_change = entries.remove(old_text)
                case _:
                    raise ToolError(_MISSING_ARGUMENTS[action])
            updated = entries.text()
            if updated != text:
                await self._workspace_files.write(Path(file), updated)
        if entry_change is None:
            return MemoryEdit(file, None, None, updated, entries.usage())
        return MemoryEdit(
            file, entry_change.before, entry_change.after, updated, entries.usage()
        )

    async def read(self, file: WorkspaceFile) -> str:
        """The file's text, empty when it does not exist yet."""
        try:
            return await self._workspace_files.read(Path(file))
        except FileNotFoundError:
            return ""

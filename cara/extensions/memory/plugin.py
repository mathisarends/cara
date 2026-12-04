import asyncio
from pathlib import Path
from typing import Literal

from harnessed import Instructions, Plugin, PluginScope, SystemPrompt, hook, tool
from harnessed.hooks import ExecuteTool, Next
from harnessed.models import ToolResult
from harnessed.tools import ToolError
from harnessed.tools.workspace import LocalFileSystem

from cara.file_changes import changed_file, normalized_path

from .entries import CHARACTER_LIMITS, MemoryEntries
from .workspace import WorkspaceFile

type MemoryAction = Literal["add", "patch", "remove"]
type MemoryTarget = Literal["TOOLS.md", "USER.md", "MEMORY.md"]

_DIARY = "DREAMS.md"
_MISSING_ARGUMENTS = {
    "add": "add needs content.",
    "patch": "patch needs old_text and content.",
    "remove": "remove needs old_text.",
}
_LIMITS = ", ".join(f"{file} {limit:,}" for file, limit in CHARACTER_LIMITS.items())
_INSTRUCTIONS = (
    "Four Markdown files in your workspace persist across conversations:\n"
    "- SOUL.md: your persona and speaking style. Change it with edit only when "
    "the user asks.\n"
    "- TOOLS.md: notes about this home's devices and tools, such as which speaker "
    "or lamp belongs to which room and the names commands expect.\n"
    "- USER.md: the user's profile, preferences, and the device location.\n"
    "- MEMORY.md: durable facts and decisions the user wants you to remember.\n"
    "Their contents follow below as they were when this conversation opened. "
    "A file without a section is empty or does not exist yet.\n\n"
    "Change TOOLS.md, USER.md and MEMORY.md only with the memory tool: add an "
    "entry, patch part of an entry when a fact changes, remove an entry that no "
    "longer holds. Each entry is one short line ending in (said) when the user "
    "stated it or (inferred) when you concluded it. Save what will matter in "
    "later conversations, not what only matters now. The tool answers with the "
    "file as it is now; the section below shows the change from the next "
    f"conversation on. Each file has a character budget ({_LIMITS}); when one "
    "is full, remove or merge entries that matter less before you add.\n\n"
    "Each night you consolidate the user's messages from earlier threads into "
    "USER.md and MEMORY.md. DREAMS.md lists each entry added or updated that "
    "way with the messages behind it. Read it when the user asks what you "
    "remembered overnight or why an entry exists.\n\n"
    "For questions about 'here' or 'near me', use the device location in USER.md. "
    "If the location is unknown, ask for the town or postcode and wait for the answer. "
    "Save the location in USER.md, then continue with the original question. "
    "Update the location when the user tells you the device has moved. "
    "Use a place named for a one-off question just for that question. "
    "For local opening hours, check the date and the specific branch's published hours."
)


class Memory(Plugin, slot="memory"):
    """Load Cara's persona, home notes, user profile, and memories into the system prompt.

    The prompt holds the files as they were when the conversation opened, so
    the cached prompt prefix survives a change. The memory tool changes the
    entry files; the file tools refuse them and the dream diary, so every
    change keeps the entry rules and the character budgets.

    ``workspace`` must be the root of the workspace that the filesystem tools
    edit, so the file names in the prompt match the paths those tools expect.
    """

    def __init__(self, workspace: Path) -> None:
        super().__init__()
        self._workspace = workspace
        self._workspace_files = LocalFileSystem(workspace)
        self._lock = asyncio.Lock()
        self._protected = {
            normalized_path(workspace / file): str(file)
            for file in (*CHARACTER_LIMITS, _DIARY)
        }

    def instructions(self) -> SystemPrompt:
        contents = Instructions.from_factory(
            factory=self._render_files, title="Workspace files"
        )
        return SystemPrompt(_INSTRUCTIONS, contents)

    @tool
    async def memory(
        self,
        action: MemoryAction,
        file: MemoryTarget,
        content: str | None = None,
        old_text: str | None = None,
    ) -> str:
        """Change your durable memory and return the file as it is now.

        add saves content as a new entry. patch replaces old_text, quoted from
        one entry, with content. remove deletes the one entry containing
        old_text.
        """
        workspace_file = WorkspaceFile(file)
        path = Path(workspace_file)
        async with self._lock:
            text = await _read_text(self._workspace_files, path)
            entries = MemoryEntries(workspace_file, text or "")
            match action:
                case "add" if content is not None:
                    outcome = entries.add(content)
                case "patch" if old_text is not None and content is not None:
                    outcome = entries.patch(old_text, content)
                case "remove" if old_text is not None:
                    outcome = entries.remove(old_text)
                case _:
                    raise ToolError(_MISSING_ARGUMENTS[action])
            updated = entries.text()
            if updated != (text or ""):
                await self._workspace_files.write(path, updated)
        return f"{outcome} {file} now holds {entries.usage()}:\n{updated}"

    @hook(ExecuteTool)
    async def _protect(self, event: ExecuteTool, next_: Next[ToolResult]) -> ToolResult:
        path = changed_file(event, self._workspace)
        file = None if path is None else self._protected.get(path)
        if file is None:
            return await next_()
        if file == _DIARY:
            return ToolResult.denied(f"{_DIARY} is written by the nightly dream only.")
        return ToolResult.denied(f"Change {file} with the memory tool.")

    async def _render_files(self, _scope: PluginScope) -> str | None:
        sections = []
        for workspace_file in WorkspaceFile:
            text = await _read_text(self._workspace_files, Path(workspace_file))
            if text and text.strip():
                section = (
                    f'<workspace_file name="{workspace_file}">\n'
                    f"{text.strip()}\n"
                    "</workspace_file>"
                )
                sections.append(section)
        return "\n\n".join(sections) or None


async def _read_text(workspace_files: LocalFileSystem, path: Path) -> str | None:
    try:
        return await workspace_files.read(path)
    except FileNotFoundError:
        return None

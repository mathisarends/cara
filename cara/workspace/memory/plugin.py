from pathlib import Path

from harnessed import Instructions, Plugin, PluginScope, hook
from harnessed.backends import LocalFilesystem
from harnessed.hooks import ExecuteTool, Next
from harnessed.kernel import Key
from harnessed.models import ToolResult

from cara.file_changes import changed_file, protected_paths

from .entries import CHARACTER_LIMITS
from .workspace import DIARY, WorkspaceFile

SOUL = Key[str]("cara.workspace.soul")

_LIMITS = ", ".join(f"{file} {limit:,}" for file, limit in CHARACTER_LIMITS.items())
_INSTRUCTIONS = (
    "Four Markdown files in your workspace persist across conversations:\n"
    "- SOUL.md: your identity, manner and spoken delivery. Both the voice and "
    "the backend use it from the next conversation. Edit it only at the user's "
    "request. Keep it short and leave tool procedures in skills.\n"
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
    "Each night you consolidate the user's messages from earlier conversations into "
    "USER.md and MEMORY.md with the same memory tool. DREAMS.md lists each "
    "entry added, updated or removed that way with the messages behind it. "
    "Read it when the user asks what you remembered overnight or why an entry "
    "exists.\n\n"
    "For questions about 'here' or 'near me', use the device location from "
    "USER.md below. When it holds none, the location is unknown: ask for the "
    "town or postcode right away, without looking anything up, and wait for "
    "the answer. "
    "Save the location in USER.md with its coordinates, so later questions need "
    "no place search, then continue with the original question. "
    "Update the location when the user tells you the device has moved. "
    "Use a place named for a one-off question just for that question. "
    "For local opening hours, check the date and the specific branch's published hours."
)


class Memory(Plugin, slot="memory"):
    def __init__(self, workspace: Path) -> None:
        super().__init__()
        self._workspace = workspace
        self._workspace_files = LocalFilesystem(workspace)
        self._protected: dict[Path, str] = {}
        for file in (*CHARACTER_LIMITS, DIARY):
            self._protected.update(
                dict.fromkeys(protected_paths(workspace / file), str(file))
            )

    def instructions(self) -> tuple[str | Instructions, ...]:
        contents = Instructions.from_factory(
            factory=self._render_files, title="Workspace files"
        )
        return _INSTRUCTIONS, contents

    @hook(ExecuteTool)
    async def _protect(self, event: ExecuteTool, next_: Next[ToolResult]) -> ToolResult:
        path = changed_file(event, self._workspace)
        file = None if path is None else self._protected.get(path)
        if file is None:
            return await next_()
        if file == str(DIARY):
            return ToolResult.denied(f"{DIARY} is written by the nightly dream only.")
        return ToolResult.denied(f"Change {file} with the memory tool.")

    async def _render_files(self, scope: PluginScope) -> str | None:
        sections = []
        for workspace_file in WorkspaceFile:
            text = await _read_text(self._workspace_files, Path(workspace_file))
            if not text:
                continue
            if workspace_file is WorkspaceFile.SOUL:
                scope.provide(SOUL, text)
            section = (
                f'<workspace_file name="{workspace_file}">\n{text}\n</workspace_file>'
            )
            sections.append(section)
        return "\n\n".join(sections) or None


async def _read_text(workspace_files: LocalFilesystem, path: Path) -> str:
    try:
        text = await workspace_files.read(path)
    except FileNotFoundError:
        return ""
    return text.strip()

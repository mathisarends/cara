from pathlib import Path

from harnessed import Instructions, Plugin, PluginScope, SystemPrompt
from harnessed.tools.workspace import LocalFileSystem

from cara.extensions.memory.workspace import WorkspaceFile

_INSTRUCTIONS = (
    "Four Markdown files in your workspace persist across conversations:\n"
    "- SOUL.md: your persona and speaking style. Change it only when the user asks.\n"
    "- TOOLS.md: notes about this home's devices and tools, such as which speaker "
    "or lamp belongs to which room and the names commands expect.\n"
    "- USER.md: the user's profile, preferences, and the device location.\n"
    "- MEMORY.md: durable facts and decisions the user wants you to remember.\n"
    "Their contents follow below as they were when this conversation opened. "
    "A file without a section is empty or does not exist yet.\n\n"
    "Change these files with edit, or with write_file for a file that does not "
    "exist yet. Keep one short entry per line and preserve the other entries. "
    "Mark each entry (said) when the user stated it or (inferred) when you "
    "concluded it. Save what will matter in later conversations, not what only "
    "matters now. After you change a file, read it before you edit it again.\n\n"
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

    ``workspace`` must be the root of the workspace that the filesystem tools
    edit, so the file names in the prompt match the paths those tools expect.
    """

    def __init__(self, workspace: Path) -> None:
        super().__init__()
        self._workspace_files = LocalFileSystem(workspace)

    def instructions(self) -> SystemPrompt:
        contents = Instructions.from_factory(
            factory=self._render_files, title="Workspace files"
        )
        return SystemPrompt(_INSTRUCTIONS, contents)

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

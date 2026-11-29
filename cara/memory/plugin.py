from enum import StrEnum
from pathlib import Path

from harnessed import Instructions, Plugin, PluginScope, SystemPrompt, tool
from harnessed.tools.workspace import LocalFileSystem


class _MemoryDocument(StrEnum):
    USER = "User.md"
    MEMORY = "Memory.md"
    SOUL = "Soul.md"


class Memory(Plugin, slot="memory"):
    """Keep Cara's persistent profile, notes, and persona in three Markdown files."""

    def __init__(self, directory: Path) -> None:
        super().__init__()
        self._memory_files = LocalFileSystem(directory)

    def instructions(self) -> SystemPrompt:
        soul = Instructions.from_factory(
            factory=self._soul_instructions, title=_MemoryDocument.SOUL
        )
        return SystemPrompt(
            "Use read_memory and write_memory to keep information across conversations. "
            "User.md holds the user's profile, preferences, and the device location. "
            "Memory.md holds durable facts and decisions the user wants you to remember. "
            "Soul.md describes your persona and speaking style. Change it only at the user's request. "
            "Before writing a document, read it and preserve its other entries.\n\n"
            "For questions about 'here' or 'near me', read User.md for the device location. "
            "If the location is unknown, ask for the town or postcode and wait for the answer. "
            "Save the location in User.md, then continue with the original question. "
            "Update the location when the user tells you the device has moved. "
            "Use a place named for a one-off question just for that question. "
            "For local opening hours, check the date and the specific branch's published hours.",
            soul,
        )

    async def _soul_instructions(self, _scope: PluginScope) -> str | None:
        path = Path(_MemoryDocument.SOUL)
        return await _read_text(self._memory_files, path)

    @tool(readonly=True)
    async def read_memory(self, document: _MemoryDocument) -> str:
        """Read the current Markdown text of a memory document."""
        document = _MemoryDocument(document)
        path = Path(document)
        text = await _read_text(self._memory_files, path)
        if text is None and document is _MemoryDocument.USER:
            legacy_path = Path("location.txt")
            location = (await _read_text(self._memory_files, legacy_path) or "").strip()
            if location:
                return f"Device location: {location}\n"
        return text or ""

    @tool
    async def write_memory(self, document: _MemoryDocument, text: str) -> str:
        """Replace the full Markdown contents of a memory document."""
        document = _MemoryDocument(document)
        path = Path(document)
        await self._memory_files.write(path, text)
        return f"Saved {document}"


async def _read_text(memory_files: LocalFileSystem, path: Path) -> str | None:
    try:
        return await memory_files.read(path)
    except FileNotFoundError:
        return None

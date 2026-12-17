from collections.abc import Callable
from typing import Literal

from harnessed import Plugin, tool

from .notes import MemoryAction, MemoryEdit, MemoryNotes
from .workspace import WorkspaceFile

type MemoryTarget = Literal["TOOLS.md", "USER.md", "MEMORY.md"]


class MemoryTool(Plugin):
    """The memory tool, the one way to change Cara's memory entries.

    Cara uses it in conversations and her nightly dream uses it too, so both
    follow the same entry rules and character budgets. ``on_edit`` sees each
    edit that changed a file.
    """

    def __init__(
        self,
        memory_notes: MemoryNotes,
        *,
        on_edit: Callable[[MemoryEdit], None] | None = None,
    ) -> None:
        super().__init__()
        self._memory_notes = memory_notes
        self._on_edit = on_edit

    @tool(
        description=(
            "Change durable memory and return the file as it is now.\n\n"
            "add saves content as a new entry. patch replaces old_text, quoted "
            "from one entry, with content. remove deletes the one entry containing "
            "old_text. Each entry is one short line ending in (said) or "
            "(inferred)."
        )
    )
    async def memory(
        self,
        action: MemoryAction,
        file: MemoryTarget,
        content: str | None = None,
        old_text: str | None = None,
    ) -> str:
        workspace_file = WorkspaceFile(file)
        edit = await self._memory_notes.change(
            action, workspace_file, content=content, old_text=old_text
        )
        changed = edit.before is not None or edit.after is not None
        if changed and self._on_edit is not None:
            self._on_edit(edit)
        return f"{_outcome(edit)} {file} now holds {edit.usage}:\n{edit.text}"


def _outcome(edit: MemoryEdit) -> str:
    match edit.before, edit.after:
        case None, None:
            return f"{edit.file} already holds this entry."
        case None, _:
            return f"Added to {edit.file}."
        case _, None:
            return f"Removed an entry from {edit.file}."
        case _:
            return f"Patched an entry in {edit.file}."

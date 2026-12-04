import re
from dataclasses import dataclass

from harnessed.tools import ToolError

from .workspace import WorkspaceFile

# The prompt carries these files in every request, so each has a budget. A
# full file needs entries removed or merged before another fits.
CHARACTER_LIMITS = {
    WorkspaceFile.TOOLS: 4_000,
    WorkspaceFile.USER: 2_500,
    WorkspaceFile.MEMORY: 4_000,
}
_MAX_ENTRY_LENGTH = 300
_MARKERS = ("(said)", "(inferred)")
_BULLET = "- "
# Zero-width and direction-changing characters can hide text from the user.
_INVISIBLE = re.compile("[\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff]")
_INJECTION = re.compile(
    r"\b(ignore|disregard|forget)\b.{0,20}\b(previous|prior|above|earlier)\b"
    r".{0,20}\binstructions\b"
    r"|</?\s*(system|workspace_file|instructions)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class EntryChange:
    # The entry replaced or removed, or ``None`` for an added one.
    before: str | None
    # The entry added or patched in, or ``None`` for a removed one.
    after: str | None


class MemoryEntries:
    """The entries of one memory file, each one marked line within a budget.

    Lines that are blank or start with ``#`` are layout, not entries, and are
    kept as they are. A change raises ``ToolError`` and leaves the entries
    unchanged when it breaks a rule.
    """

    def __init__(self, file: WorkspaceFile, text: str) -> None:
        self._file = file
        self._limit = CHARACTER_LIMITS[file]
        self._lines = text.splitlines()

    def add(self, entry: str) -> EntryChange | None:
        """Append an entry; ``None`` when the file already holds it."""
        line = _entry_line(entry)
        key = comparable_entry(line)
        if any(comparable_entry(existing) == key for existing in self._entries()):
            return None
        updated = [*self._lines, line]
        self._check_budget(updated)
        self._lines = updated
        return EntryChange(None, line)

    def patch(self, old_text: str, new_text: str) -> EntryChange:
        """Replace ``old_text`` within the one entry that contains it."""
        index = self._index_of(old_text)
        before = self._lines[index]
        line = _entry_line(before.replace(old_text, new_text, 1))
        updated = self._lines.copy()
        updated[index] = line
        if len(line) > len(before):
            self._check_budget(updated)
        self._lines = updated
        return EntryChange(before, line)

    def remove(self, old_text: str) -> EntryChange:
        """Remove the one entry that contains ``old_text``."""
        index = self._index_of(old_text)
        before = self._lines.pop(index)
        return EntryChange(before, None)

    def usage(self) -> str:
        return f"{len(self.text()):,} of {self._limit:,} characters"

    def text(self) -> str:
        return "\n".join(self._lines) + "\n" if self._lines else ""

    def _entries(self) -> list[str]:
        return [line for line in self._lines if _is_entry(line)]

    def _index_of(self, old_text: str) -> int:
        if not old_text.strip():
            raise ToolError("old_text must quote part of an entry.")
        matches = [
            index
            for index, line in enumerate(self._lines)
            if _is_entry(line) and old_text in line
        ]
        if len(matches) != 1:
            raise ToolError(
                f"old_text must occur in exactly one entry of {self._file}; it "
                f"occurs in {len(matches)}. Quote a passage unique to the entry."
            )
        return matches[0]

    def _check_budget(self, lines: list[str]) -> None:
        length = len("\n".join(lines)) + 1
        if length > self._limit:
            raise ToolError(
                f"{self._file} would hold {length:,} of {self._limit:,} characters. "
                "Remove or merge entries that matter less, then try again."
            )


def comparable_entry(line: str) -> str:
    """An entry reduced to what tells it apart: no bullet, no case."""
    return line.strip().removeprefix(_BULLET).strip().casefold()


def _entry_line(entry: str) -> str:
    text = entry.strip().removeprefix(_BULLET).strip()
    if not text:
        raise ToolError("An entry needs text.")
    if "\n" in text or "\r" in text:
        raise ToolError(
            "An entry is one line. Save separate facts as separate entries."
        )
    if len(text) > _MAX_ENTRY_LENGTH:
        raise ToolError(
            f"An entry has at most {_MAX_ENTRY_LENGTH} characters; this one has "
            f"{len(text)}. Shorten it or split it into separate facts."
        )
    if not text.endswith(_MARKERS):
        raise ToolError(
            "End the entry with (said) when the user stated it or (inferred) "
            "when you concluded it."
        )
    if _INVISIBLE.search(text) or _INJECTION.search(text):
        raise ToolError(
            "Memory joins your instructions, so it cannot hold hidden characters "
            "or text that reads as instructions to an assistant."
        )
    return f"{_BULLET}{text}"


def _is_entry(line: str) -> bool:
    stripped = line.strip()
    return bool(stripped) and not stripped.startswith("#")

from enum import StrEnum
from pathlib import Path

DIARY = Path("DREAMS.md")


class WorkspaceFile(StrEnum):
    SOUL = "SOUL.md"
    TOOLS = "TOOLS.md"
    USER = "USER.md"
    MEMORY = "MEMORY.md"

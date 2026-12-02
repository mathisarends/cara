from enum import StrEnum


class WorkspaceFile(StrEnum):
    """The Markdown files that carry Cara's memory across conversations."""

    # Ordered from most to least stable, so a changed note invalidates as little
    # of the cached prompt prefix as possible.
    SOUL = "SOUL.md"
    TOOLS = "TOOLS.md"
    USER = "USER.md"
    MEMORY = "MEMORY.md"

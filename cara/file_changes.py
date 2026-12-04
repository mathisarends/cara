import os
from pathlib import Path

from harnessed.hooks import ExecuteTool
from harnessed.plugins import FilesystemAction

# The file tools that change a file rather than read it.
_CHANGING_ACTIONS = (
    FilesystemAction.WRITE,
    FilesystemAction.EDIT,
    FilesystemAction.DELETE,
)


def changed_file(event: ExecuteTool, workspace: Path) -> Path | None:
    """The file a file tool call is about to change, or ``None`` for other calls.

    ``workspace`` must be the root the file tools resolve their paths against.
    The path is normalized like ``normalized_path``, so the two compare equal.
    """
    if not any(event.matches(action) for action in _CHANGING_ACTIONS):
        return None
    # Arguments were validated against the tool's schema before execution.
    relative = event.call.arguments["path"]
    return normalized_path(workspace / relative)


def normalized_path(path: Path) -> Path:
    """Resolve links and dots, and fold case where the file system ignores it."""
    resolved = path.resolve()
    return Path(os.path.normcase(resolved))

import os
from pathlib import Path

from harnessed.hooks import ExecuteTool
from harnessed.plugins import FilesystemAction

_CHANGING_ACTIONS = (
    FilesystemAction.WRITE,
    FilesystemAction.EDIT,
    FilesystemAction.DELETE,
)


def changed_file(event: ExecuteTool, workspace: Path) -> Path | None:
    if not any(event.matches(action) for action in _CHANGING_ACTIONS):
        return None
    relative = event.call.arguments["path"]
    return normalized_path(workspace / relative)


def normalized_path(path: Path) -> Path:
    resolved = path.resolve()
    return Path(os.path.normcase(resolved))

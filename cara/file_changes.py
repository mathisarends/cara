import os
from pathlib import Path

from harnessed.hooks import ExecuteTool
from harnessed.plugins import FileAction

_CHANGING_ACTIONS = (
    FileAction.WRITE,
    FileAction.EDIT,
    FileAction.DELETE,
)


def changed_file(event: ExecuteTool, workspace: Path) -> Path | None:
    if not any(event.matches(action) for action in _CHANGING_ACTIONS):
        return None
    path = workspace / event.call.arguments["path"]
    if event.matches(FileAction.DELETE):
        return _entry_path(path)
    return normalized_path(path)


def protected_paths(path: Path) -> set[Path]:
    paths = {normalized_path(path)}
    entry = _entry_path(path)
    while entry not in paths:
        paths.add(entry)
        if not entry.is_symlink():
            break
        entry = _entry_path(entry.parent / entry.readlink())
    return paths


def normalized_path(path: Path) -> Path:
    resolved = path.resolve()
    return Path(os.path.normcase(resolved))


def _entry_path(path: Path) -> Path:
    return Path(os.path.normcase(path.parent.resolve() / path.name))

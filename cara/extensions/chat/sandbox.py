import shutil
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path

_SEEDED_FILES = (
    "cara.yml",
    "SOUL.md",
    "TOOLS.md",
    "USER.md",
    "MEMORY.md",
    "HEARTBEAT.md",
    "bundles.yaml",
)
_SEEDED_DIRECTORIES = ("skills", "bundles")
_SEEDED_DATABASES = ("listening.sqlite3",)
_MARKER = ".cara-chat"


def prepare_sandbox(source: Path, home: Path, *, reset: bool = False) -> bool:
    if home.resolve() == source.resolve():
        return False
    marker = home / _MARKER
    if marker.is_file():
        if not reset:
            return False
        shutil.rmtree(home)
    elif home.exists() and any(home.iterdir()):
        raise ValueError(f"{home} is not a chat directory; choose another --home")
    home.mkdir(parents=True, exist_ok=True)
    _seed(source, home)
    seeded_at = datetime.now().astimezone().isoformat(timespec="seconds")
    marker.write_text(f"Seeded from {source} at {seeded_at}\n", encoding="utf-8")
    return True


def _seed(source: Path, home: Path) -> None:
    for name in _SEEDED_FILES:
        if (source / name).is_file():
            shutil.copy2(source / name, home / name)
    for name in _SEEDED_DIRECTORIES:
        if (source / name).is_dir():
            shutil.copytree(source / name, home / name)
    for name in _SEEDED_DATABASES:
        if (source / name).is_file():
            _snapshot(source / name, home / name)


def _snapshot(database: Path, copy: Path) -> None:
    read_only = f"{database.resolve().as_uri()}?mode=ro"
    with (
        closing(sqlite3.connect(read_only, uri=True)) as original,
        closing(sqlite3.connect(copy)) as snapshot,
    ):
        original.backup(snapshot)

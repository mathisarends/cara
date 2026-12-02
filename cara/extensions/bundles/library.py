import asyncio
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Annotated

import yaml
from harnessed.kernel import run_sync
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .manifest import BundleManifest

MANIFEST_FILE = "bundle.yaml"
INSTRUCTIONS_FILE = "INSTRUCTIONS.md"
SKILLS_DIRECTORY = "skills"
PLUGIN_FILE = "plugin.py"

_NAME_PATTERN = r"^[a-z][a-z0-9-]{0,31}$"

type BundleName = Annotated[
    str,
    Field(pattern=_NAME_PATTERN, description="The bundle's folder name"),
]


class BundleError(Exception):
    """A bundle that does not exist or whose files cannot be read."""


@dataclass(frozen=True, slots=True)
class BundleFiles:
    """What one bundle folder contributes, read once when it is activated."""

    name: str
    manifest: BundleManifest
    instructions: str | None
    skills: Path | None
    plugin: Path | None


class _EnabledBundles(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: list[Annotated[str, Field(pattern=_NAME_PATTERN)]] = []


class BundleLibrary:
    """The bundle folders in Cara's workspace and which of them are enabled.

    Each folder under the directory is one bundle. The enabled list lives in its
    own file, so every new session activates the same bundles. One library is
    shared by all sessions, so changes to that file do not overwrite each other.
    """

    def __init__(self, directory: Path, enabled_file: Path) -> None:
        self._directory = directory
        self._enabled_file = enabled_file
        self._changing = asyncio.Lock()

    @property
    def directory(self) -> Path:
        return self._directory

    async def names(self) -> list[str]:
        return await run_sync(partial(_bundle_names, self._directory))

    async def read(self, name: str) -> BundleFiles:
        return await run_sync(partial(_read_bundle, self._directory, name))

    async def enabled(self) -> list[str]:
        enabled = await run_sync(partial(_read_enabled, self._enabled_file))
        return enabled.enabled

    async def enable(self, name: str) -> None:
        async with self._changing:
            names = await self.enabled()
            if name not in names:
                await self._write([*names, name])

    async def disable(self, name: str) -> None:
        async with self._changing:
            names = await self.enabled()
            if name in names:
                remaining = [other for other in names if other != name]
                await self._write(remaining)

    async def _write(self, names: list[str]) -> None:
        enabled = _EnabledBundles(enabled=names)
        await run_sync(partial(_write_enabled, self._enabled_file, enabled))


def _bundle_names(directory: Path) -> list[str]:
    if not directory.is_dir():
        return []
    return sorted(
        path.name for path in directory.iterdir() if (path / MANIFEST_FILE).is_file()
    )


def _read_bundle(directory: Path, name: str) -> BundleFiles:
    folder = directory / name
    manifest_path = folder / MANIFEST_FILE
    try:
        content = manifest_path.read_text(encoding="utf-8")
    except FileNotFoundError as error:
        raise BundleError(f"There is no bundle named {name!r}") from error
    try:
        manifest = BundleManifest.model_validate(yaml.safe_load(content))
    except (yaml.YAMLError, ValidationError) as error:
        raise BundleError(f"{manifest_path.as_posix()} is invalid: {error}") from error
    instructions_path = folder / INSTRUCTIONS_FILE
    instructions = None
    if instructions_path.is_file():
        instructions = instructions_path.read_text(encoding="utf-8").strip() or None
    skills = folder / SKILLS_DIRECTORY
    plugin = folder / PLUGIN_FILE
    return BundleFiles(
        name=name,
        manifest=manifest,
        instructions=instructions,
        skills=skills.absolute() if skills.is_dir() else None,
        plugin=plugin if plugin.is_file() else None,
    )


def _read_enabled(path: Path) -> _EnabledBundles:
    try:
        content = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return _EnabledBundles()
    return _EnabledBundles.model_validate(yaml.safe_load(content) or {})


def _write_enabled(path: Path, enabled: _EnabledBundles) -> None:
    content = yaml.safe_dump(enabled.model_dump(), sort_keys=False)
    path.write_text(content, encoding="utf-8")

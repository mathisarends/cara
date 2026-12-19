import asyncio
import io
import logging
from collections.abc import AsyncGenerator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from pathlib import Path

import yaml
from pydantic import ValidationError
from ruamel.yaml import YAML
from ruamel.yaml import YAMLError as RoundTripYAMLError
from ruamel.yaml.comments import CommentedMap
from ruamel.yaml.representer import RoundTripRepresenter

from .schema import CaraSettings, parse_settings

logger = logging.getLogger(__name__)

type SettingsListener = Callable[[CaraSettings], Awaitable[None]]


class SettingsError(ValueError):
    pass


class SettingsFile:
    def __init__(self, path: Path, listeners: Sequence[SettingsListener]) -> None:
        self._path = path
        self._listeners = tuple(listeners)
        self._lock = asyncio.Lock()
        self._modified = _modified(path)

    @property
    def path(self) -> Path:
        return self._path

    async def set_value(self, section: str, key: str, value: str) -> None:
        async with self._lock:
            previous = await asyncio.to_thread(_read, self._path)
            content = _with_value(previous, section, key, value)
            settings = _parsed(content)
            await self._apply(settings)
            await asyncio.to_thread(self._path.write_bytes, content)
            self._modified = _modified(self._path)

    @asynccontextmanager
    async def edit(self) -> AsyncGenerator[None]:
        async with self._lock:
            previous = await asyncio.to_thread(_read, self._path)
            yield
            current = await asyncio.to_thread(_read, self._path)
            if current != previous:
                try:
                    settings = _parsed(current)
                    await self._apply(settings)
                except SettingsError:
                    await asyncio.to_thread(_restore, self._path, previous)
                    raise
            self._modified = _modified(self._path)

    async def reload(self) -> None:
        async with self._lock:
            modified = _modified(self._path)
            if modified == self._modified:
                return
            self._modified = modified
            content = await asyncio.to_thread(_read, self._path)
            try:
                settings = _parsed(content)
                await self._apply(settings)
            except SettingsError as error:
                logger.warning("Ignoring the change to %s: %s", self._path, error)

    async def _apply(self, settings: CaraSettings) -> None:
        for listener in self._listeners:
            try:
                await listener(settings)
            except Exception as error:
                raise SettingsError(f"Cannot apply the settings: {error}") from error


def _parsed(content: bytes) -> CaraSettings:
    try:
        text = content.decode("utf-8")
        return parse_settings(text)
    except (UnicodeDecodeError, yaml.YAMLError, ValidationError) as error:
        raise SettingsError(str(error)) from error


def _with_value(content: bytes, section: str, key: str, value: str) -> bytes:
    round_trip = _comment_preserving_yaml()
    try:
        data = round_trip.load(content) if content.strip() else None
    except RoundTripYAMLError as error:
        raise SettingsError(f"cara.yml is not valid YAML: {error}") from error
    if data is None:
        data = CommentedMap()
    if not isinstance(data, CommentedMap):
        raise SettingsError("cara.yml must hold a mapping of sections")
    section_values = data.get(section)
    if section_values is None:
        section_values = CommentedMap()
        data[section] = section_values
    if not isinstance(section_values, CommentedMap):
        raise SettingsError(f"{section} in cara.yml must be a mapping")
    section_values[key] = value
    stream = io.StringIO()
    round_trip.dump(data, stream)
    return stream.getvalue().encode("utf-8")


def _comment_preserving_yaml() -> YAML:
    round_trip = YAML()
    round_trip.preserve_quotes = True
    round_trip.width = 4096
    round_trip.indent(mapping=2, sequence=4, offset=2)
    round_trip.representer.add_representer(type(None), _represent_null)
    return round_trip


def _represent_null(representer: RoundTripRepresenter, _value: None) -> object:
    return representer.represent_scalar("tag:yaml.org,2002:null", "null")


def _read(path: Path) -> bytes:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return b""


def _restore(path: Path, content: bytes) -> None:
    path.write_bytes(content)


def _modified(path: Path) -> int | None:
    try:
        return path.stat().st_mtime_ns
    except FileNotFoundError:
        return None

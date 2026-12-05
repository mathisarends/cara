import asyncio
import io
import logging
from collections.abc import AsyncGenerator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from pathlib import Path

import yaml
from harnessed import Plugin, PluginScope, hook
from harnessed.hooks import ExecuteTool, Next
from harnessed.models import ToolResult
from harnessed.plugins import FilesystemAction
from pydantic import ValidationError
from ruamel.yaml import YAML
from ruamel.yaml import YAMLError as RoundTripYAMLError
from ruamel.yaml.comments import CommentedMap
from ruamel.yaml.representer import RoundTripRepresenter

from .file_changes import changed_file, normalized_path
from .settings import CaraSettings, parse_settings

logger = logging.getLogger(__name__)

type SettingsListener = Callable[[CaraSettings], Awaitable[None]]

_INSTRUCTIONS = (
    "cara.yml in your workspace holds your settings. Change it only when the "
    "user asks. Every change you make to it with the file tools is checked: an "
    "invalid one is undone, and the error says which rule it broke. The "
    "wake_word section applies at once; other sections apply after Cara "
    "restarts."
)
_POLL_INTERVAL_SECONDS = 2.0


class SettingsError(ValueError):
    """Content of cara.yml that Cara cannot run with."""


class SettingsFile:
    """cara.yml while Cara runs: each change is checked, then applied live.

    ``listeners`` receive the settings after every valid change and apply the
    parts that can change while Cara runs. A listener that raises rejects the
    change like invalid content does, and the file keeps its previous text.
    """

    def __init__(self, path: Path, listeners: Sequence[SettingsListener]) -> None:
        self._path = path
        self._listeners = tuple(listeners)
        self._lock = asyncio.Lock()
        self._modified = _modified(path)

    @property
    def path(self) -> Path:
        return self._path

    async def set_value(self, section: str, key: str, value: str) -> None:
        """Set ``key`` in ``section`` and apply it, keeping the file's comments.

        Raises ``SettingsError`` and leaves the file unchanged when the new
        value breaks the settings.
        """
        async with self._lock:
            previous = await asyncio.to_thread(_read, self._path)
            content = _with_value(previous, section, key, value)
            settings = _parsed(content)
            await self._apply(settings)
            await asyncio.to_thread(self._path.write_bytes, content)
            self._modified = _modified(self._path)

    @asynccontextmanager
    async def edit(self) -> AsyncGenerator[None]:
        """Let the caller change the file, then apply the change or undo it.

        Raises ``SettingsError`` once the previous content is back in place
        when the change breaks the settings.
        """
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
        """Apply the file if it changed since Cara last read it.

        An invalid file is logged and ignored, so Cara keeps listening as
        before until it is fixed.
        """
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
            # Each listener fails in its own way, such as a model that does not load.
            except Exception as error:
                raise SettingsError(f"Cannot apply the settings: {error}") from error


class SettingsGuard(Plugin):
    """Check every change the file tools make to cara.yml and apply it live.

    ``workspace`` must be the root that the file tools resolve paths against.
    """

    def __init__(self, settings_file: SettingsFile, workspace: Path) -> None:
        super().__init__()
        self._settings_file = settings_file
        self._workspace = workspace

    def instructions(self) -> str:
        return _INSTRUCTIONS

    @hook(ExecuteTool)
    async def _check(self, event: ExecuteTool, next_: Next[ToolResult]) -> ToolResult:
        path = changed_file(event, self._workspace)
        settings_path = normalized_path(self._settings_file.path)
        if path != settings_path:
            return await next_()
        if event.matches(FilesystemAction.DELETE):
            return ToolResult.denied("Cara needs cara.yml; change it instead.")
        try:
            async with self._settings_file.edit():
                result = await next_()
        except SettingsError as error:
            return ToolResult.error(f"cara.yml is unchanged. {error}")
        return result


class SettingsReload(Plugin):
    """Apply changes to cara.yml made outside Cara, such as in an editor."""

    def __init__(self, settings_file: SettingsFile) -> None:
        super().__init__()
        self._settings_file = settings_file

    async def setup(self, scope: PluginScope) -> None:
        task = asyncio.create_task(self._watch(), name="settings-reload")
        task.add_done_callback(_report_failure)
        scope.effect(lambda: _stop(task))

    async def _watch(self) -> None:
        while True:
            await asyncio.sleep(_POLL_INTERVAL_SECONDS)
            await self._settings_file.reload()


def _parsed(content: bytes) -> CaraSettings:
    try:
        text = content.decode("utf-8")
        return parse_settings(text)
    except (UnicodeDecodeError, yaml.YAMLError, ValidationError) as error:
        raise SettingsError(str(error)) from error


def _with_value(content: bytes, section: str, key: str, value: str) -> bytes:
    round_trip = _round_trip_yaml()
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


def _round_trip_yaml() -> YAML:
    # Keeps comments, quotes and flow style. The indentation matches
    # examples/cara.yml, where list items sit two spaces under their key.
    round_trip = YAML()
    round_trip.preserve_quotes = True
    round_trip.width = 4096
    round_trip.indent(mapping=2, sequence=4, offset=2)
    round_trip.representer.add_representer(type(None), _represent_null)
    return round_trip


def _represent_null(representer: RoundTripRepresenter, _value: None) -> object:
    # ruamel writes None as an empty value; cara.yml spells it null.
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


async def _stop(task: asyncio.Task[None]) -> None:
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


def _report_failure(task: asyncio.Task[None]) -> None:
    if not task.cancelled() and (error := task.exception()) is not None:
        logger.error("Watching cara.yml stopped", exc_info=error)

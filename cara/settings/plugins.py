import asyncio
import logging
from pathlib import Path

from harnessed import Plugin, PluginScope, hook
from harnessed.hooks import ExecuteTool, Next
from harnessed.models import ToolResult
from harnessed.plugins import FilesystemAction

from cara.file_changes import changed_file, normalized_path

from .file import SettingsError, SettingsFile

logger = logging.getLogger(__name__)

_INSTRUCTIONS = (
    "cara.yml in your workspace holds your settings. Change it only when the "
    "user asks. Every change you make to it with the file tools is checked: an "
    "invalid one is undone, and the error says which rule it broke. The "
    "wake_word section and rules for active fast_path plugins apply live. "
    "Changes to device routing, plugin activation and the local recognition "
    "model apply after Cara restarts."
)
_POLL_INTERVAL_SECONDS = 2.0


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


async def _stop(task: asyncio.Task[None]) -> None:
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


def _report_failure(task: asyncio.Task[None]) -> None:
    if not task.cancelled() and (error := task.exception()) is not None:
        logger.error("Watching cara.yml stopped", exc_info=error)

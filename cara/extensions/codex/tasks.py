from pathlib import Path
from types import TracebackType
from typing import Self

from cara.tasks import TaskAssignment, TaskWorker

from .app_server import CodexAppServer
from .settings import CodexSettings
from .threads import CodexThreads
from .worker import CodexWorker
from .worktrees import TaskDirectories


class CodexTasks:
    """Run Cara's background tasks on the Codex CLI.

    All tasks share one Codex app-server, which starts with the first task.
    ``directory`` keeps the tasks' folders, worktrees and thread IDs. Enter
    before use; leaving stops Codex.
    """

    def __init__(self, settings: CodexSettings, directory: Path) -> None:
        self._settings = settings
        self._app_server = CodexAppServer(settings.command)
        self._codex_threads = CodexThreads(directory / "threads.json")
        self._task_directories = TaskDirectories(directory, settings.workspaces)

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self._app_server.close()

    @property
    def workspaces(self) -> tuple[str, ...]:
        return tuple(self._settings.workspaces)

    def worker(self, assignment: TaskAssignment) -> TaskWorker:
        return CodexWorker(
            self._app_server,
            self._codex_threads,
            self._task_directories,
            assignment,
            settings=self._settings,
        )

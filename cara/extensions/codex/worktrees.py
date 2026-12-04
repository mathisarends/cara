import asyncio
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class TaskDirectory:
    path: Path
    # The branch the task works on; ``None`` for a task without a workspace.
    branch: str | None


class TaskDirectories:
    """Give each task a directory of its own below ``root``.

    A task in a workspace works in a git worktree of that repository on the
    branch ``cara/<session ID>``, so the user's checkout stays as it is. A task
    without a workspace works in an empty folder. A follow-up gets the same
    directory again.
    """

    def __init__(self, root: Path, workspaces: Mapping[str, Path]) -> None:
        self._root = root
        self._workspaces = dict(workspaces)

    async def open(self, session_id: str, workspace: str | None) -> TaskDirectory:
        if workspace is None:
            scratch = self._root / "scratch" / session_id
            scratch.mkdir(parents=True, exist_ok=True)
            return TaskDirectory(scratch, None)
        repository = self._workspaces.get(workspace)
        if repository is None:
            raise ValueError(f"No workspace is named {workspace!r}")
        worktree = self._root / "worktrees" / session_id
        branch = f"cara/{session_id}"
        await _open_worktree(repository, worktree, branch)
        return TaskDirectory(worktree, branch)


async def _open_worktree(repository: Path, directory: Path, branch: str) -> None:
    # A worktree that is already there stays as it is, so a follow-up
    # continues on it. A new branch starts at the repository's current commit.
    if directory.exists():
        return
    directory.parent.mkdir(parents=True, exist_ok=True)
    reference = f"refs/heads/{branch}"
    branch_exists = await _git(repository, "show-ref", "--verify", "--quiet", reference)
    if branch_exists:
        await _require_git(repository, "worktree", "add", str(directory), branch)
    else:
        await _require_git(
            repository, "worktree", "add", "-b", branch, str(directory), "HEAD"
        )


async def _require_git(repository: Path, *arguments: str) -> None:
    if not await _git(repository, *arguments):
        command = " ".join(arguments)
        raise RuntimeError(f"git {command} failed in {repository}")


async def _git(repository: Path, *arguments: str) -> bool:
    process = await asyncio.create_subprocess_exec(
        "git",
        "-C",
        str(repository),
        *arguments,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    return await process.wait() == 0

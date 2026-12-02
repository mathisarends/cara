from enum import StrEnum
from pathlib import Path
from typing import Annotated

from harnessed import Plugin, needs, tool
from harnessed.models import ToolResult
from harnessed.plugins.shell import proc_result
from harnessed.tools.workspace import ShellBackend
from pydantic import Field

_TIMEOUT_SECONDS = 30.0


class CommandAction(StrEnum):
    """Stable keys that approvals and hooks use to select the command tools."""

    RUN = "run_command"


class Commands(Plugin, slot="commands"):
    """Run the command-line programs that Cara's skills describe.

    Skills explain each program's arguments, so the model needs no dedicated
    tool per device. The workspace provides the shell backend and its directory.
    Any program can run; add ``AllowedPrograms`` to restrict which ones.
    """

    _shell = needs(ShellBackend)

    @tool(action=CommandAction.RUN)
    async def run_command(
        self, argv: Annotated[list[str], Field(min_length=1)]
    ) -> ToolResult:
        """Run a program with argv, without shell expansion.

        Load the skill for a program before you run it.
        """
        result = await self._shell.run(
            argv, cwd=Path(), timeout_seconds=_TIMEOUT_SECONDS
        )
        return proc_result(result)

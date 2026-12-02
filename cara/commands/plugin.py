from collections.abc import Iterable
from pathlib import Path
from typing import Annotated

from harnessed import Plugin, needs, tool
from harnessed.models import ToolResult
from harnessed.plugins.shell import proc_result
from harnessed.tools import ToolError
from harnessed.tools.workspace import ShellBackend
from pydantic import Field

_TIMEOUT_SECONDS = 30.0


class Commands(Plugin, slot="commands"):
    """Run the command-line programs that Cara's skills describe, and nothing else.

    Skills explain each program's arguments, so the model needs no dedicated
    tool per device. The workspace provides the shell backend and its directory.
    """

    _shell = needs(ShellBackend)

    def __init__(self, programs: Iterable[str]) -> None:
        super().__init__()
        self._programs = frozenset(programs)
        if not self._programs:
            raise ValueError("Commands needs at least one allowed program")

    @tool
    async def run_command(
        self, argv: Annotated[list[str], Field(min_length=1)]
    ) -> ToolResult:
        """Run an allowed program with argv, without shell expansion.

        Load the skill for a program before you run it.
        """
        program = argv[0]
        if program not in self._programs:
            allowed = ", ".join(sorted(self._programs))
            raise ToolError(
                f"{program} is not an allowed program. Use one of: {allowed}"
            )
        result = await self._shell.run(
            argv, cwd=Path(), timeout_seconds=_TIMEOUT_SECONDS
        )
        return proc_result(result)

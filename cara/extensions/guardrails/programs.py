from collections.abc import Iterable

from harnessed import Plugin, PluginScope, hook
from harnessed.hooks import ExecuteTool
from harnessed.kernel import Next
from harnessed.models import ToolResult
from harnessed.plugins import ShellAction

from cara.programs import ProgramAllowlist

# The shell tools that start a program.
_STARTING_ACTIONS = (ShellAction.EXECUTE, ShellAction.START)


class AllowedPrograms(Plugin, slot="allowed_programs"):
    """Let the shell tools start only the allowed programs, and nothing else.

    Without this plugin, the shell runs any program. Active plugins can add
    programs through the ``ProgramAllowlist`` service this plugin provides.
    """

    def __init__(self, programs: Iterable[str] = ()) -> None:
        super().__init__()
        self._programs = tuple(programs)

    async def setup(self, scope: PluginScope) -> None:
        self._allowlist = ProgramAllowlist(self._programs)
        scope.provide(ProgramAllowlist, self._allowlist)

    @hook(ExecuteTool)
    async def restrict(self, event: ExecuteTool, next_: Next[ToolResult]) -> ToolResult:
        if not any(event.matches(action) for action in _STARTING_ACTIONS):
            return await next_()
        # Arguments were validated against the tool's schema before execution.
        program = event.call.arguments["argv"][0]
        if program in self._allowlist:
            return await next_()
        allowed = ", ".join(sorted(self._allowlist.programs)) or "none"
        return ToolResult.denied(
            f"{program} is not an allowed program. Use one of: {allowed}"
        )

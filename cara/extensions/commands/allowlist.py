from collections import Counter
from collections.abc import Callable, Iterable

from harnessed import Plugin, PluginScope, hook
from harnessed.hooks import ExecuteTool
from harnessed.kernel import Next
from harnessed.models import ToolResult

from cara.extensions.commands.plugin import CommandAction


class ProgramAllowlist:
    """The programs that run_command may start.

    Plugins such as bundles add the programs they declare while they are
    active. Two plugins may allow the same program; it stays allowed until
    both have revoked it.
    """

    def __init__(self, programs: Iterable[str]) -> None:
        self._grants = Counter(programs)

    def __contains__(self, program: object) -> bool:
        return program in self._grants

    @property
    def programs(self) -> frozenset[str]:
        return frozenset(self._grants)

    def allow(self, programs: Iterable[str]) -> Callable[[], None]:
        """Allow ``programs`` until the returned callback revokes them."""
        granted = Counter(programs)
        self._grants.update(granted)
        revoked = False

        def revoke() -> None:
            nonlocal revoked
            if revoked:
                return
            revoked = True
            self._grants.subtract(granted)
            for program in granted:
                if self._grants[program] <= 0:
                    del self._grants[program]

        return revoke


class AllowedPrograms(Plugin, slot="allowed_programs"):
    """Let run_command start only the allowed programs, and nothing else.

    Without this plugin, ``Commands`` runs any program. Active plugins can add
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
        if not event.matches(CommandAction.RUN):
            return await next_()
        # Arguments were validated against run_command's schema before execution.
        program = event.call.arguments["argv"][0]
        if program in self._allowlist:
            return await next_()
        allowed = ", ".join(sorted(self._allowlist.programs)) or "none"
        return ToolResult.denied(
            f"{program} is not an allowed program. Use one of: {allowed}"
        )

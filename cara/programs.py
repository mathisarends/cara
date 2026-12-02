from collections import Counter
from collections.abc import Callable, Iterable
from enum import StrEnum


class CommandAction(StrEnum):
    """Stable keys that approvals and hooks use to select the command tools."""

    RUN = "run_command"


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

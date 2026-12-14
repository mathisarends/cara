from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .recognition import LocalCommands

__all__ = ["LocalCommands"]


def __getattr__(name: str) -> object:
    if name == "LocalCommands":
        from .recognition import LocalCommands

        return LocalCommands
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

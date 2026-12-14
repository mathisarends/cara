from typing import TYPE_CHECKING

from .settings import SonosRule, SonosSettings

if TYPE_CHECKING:
    from .commands import SonosCommands
    from .speaker import SonosSpeaker

__all__ = ["SonosCommands", "SonosRule", "SonosSettings", "SonosSpeaker"]


def __getattr__(name: str) -> object:
    if name == "SonosCommands":
        from .commands import SonosCommands

        return SonosCommands

    # The speaker needs the "sonos" extra; cara.yml loads its settings without it.
    if name == "SonosSpeaker":
        from .speaker import SonosSpeaker

        return SonosSpeaker
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

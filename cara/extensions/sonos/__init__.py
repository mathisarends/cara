from typing import TYPE_CHECKING

from .settings import SonosSettings

if TYPE_CHECKING:
    from .speaker import SonosSpeaker

__all__ = ["SonosSettings", "SonosSpeaker"]


def __getattr__(name: str) -> object:
    # The speaker needs the "sonos" extra; cara.yml loads its settings without it.
    if name == "SonosSpeaker":
        from .speaker import SonosSpeaker

        return SonosSpeaker
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

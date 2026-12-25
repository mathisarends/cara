from typing import TYPE_CHECKING

from .beatsync import BeatSyncSettings, BeatSyncTools, HueBeatSync
from .voice import HueLightsRule, HueSceneRule

if TYPE_CHECKING:
    from .commands import HueCommands
    from .plugin import HueActivity

__all__ = [
    "BeatSyncSettings",
    "BeatSyncTools",
    "HueActivity",
    "HueBeatSync",
    "HueCommands",
    "HueLightsRule",
    "HueSceneRule",
]


def __getattr__(name: str) -> object:
    if name == "HueCommands":
        from .commands import HueCommands

        return HueCommands
    if name == "HueActivity":
        from .plugin import HueActivity

        return HueActivity
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

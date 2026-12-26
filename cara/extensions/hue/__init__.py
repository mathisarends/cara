from typing import TYPE_CHECKING

from .beatsync import BeatSyncSettings, BeatSyncTools, HueBeatSync

if TYPE_CHECKING:
    from .plugin import HueActivity

__all__ = [
    "BeatSyncSettings",
    "BeatSyncTools",
    "HueActivity",
    "HueBeatSync",
]


def __getattr__(name: str) -> object:
    if name == "HueActivity":
        from .plugin import HueActivity

        return HueActivity
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

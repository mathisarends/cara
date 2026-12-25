from typing import TYPE_CHECKING

from .settings import OpenAILiveSettings

if TYPE_CHECKING:
    from .plugin import OpenAILive

__all__ = ["OpenAILive", "OpenAILiveSettings"]


def __getattr__(name: str) -> object:
    if name == "OpenAILive":
        from .plugin import OpenAILive

        return OpenAILive
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

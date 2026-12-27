from typing import TYPE_CHECKING

from .settings import CustomVoice, LiveTransport, OpenAILiveSettings

if TYPE_CHECKING:
    from .plugin import OpenAILive, attach_live

__all__ = [
    "CustomVoice",
    "LiveTransport",
    "OpenAILive",
    "OpenAILiveSettings",
    "attach_live",
]


def __getattr__(name: str) -> object:
    if name == "OpenAILive":
        from .plugin import OpenAILive

        return OpenAILive
    if name == "attach_live":
        from .plugin import attach_live

        return attach_live
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

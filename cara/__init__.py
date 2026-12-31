from importlib import import_module
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .agent import AgentStarted, Conversation, ConversationHost, run_channels

__all__ = [
    "AgentStarted",
    "Conversation",
    "ConversationHost",
    "run_channels",
]


def __getattr__(name: str) -> object:
    if name in __all__:
        return getattr(import_module(".agent", __name__), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

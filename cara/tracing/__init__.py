from typing import TYPE_CHECKING

from .settings import TracingSettings

if TYPE_CHECKING:
    from .tracer import Tracing

__all__ = ["Tracing", "TracingSettings"]


def __getattr__(name: str) -> object:
    if name == "Tracing":
        from .tracer import Tracing

        return Tracing
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

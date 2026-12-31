from importlib import import_module
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .integration import create_integration

__all__ = ["create_integration"]


def __getattr__(name: str) -> object:
    if name == "create_integration":
        return import_module(".integration", __name__).create_integration
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

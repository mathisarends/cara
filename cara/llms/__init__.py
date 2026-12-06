from typing import TYPE_CHECKING

from .classification import Classification, classify
from .codex import CodexCliCredentials
from .plugin import LlmChoice, ModelSwitching
from .settings import LlmOption, LlmSettings, SystemOneSettings
from .switchable import SwitchableModel

if TYPE_CHECKING:
    from .typesafe import SystemOneModel, open_system_one

__all__ = [
    "Classification",
    "CodexCliCredentials",
    "LlmChoice",
    "LlmOption",
    "LlmSettings",
    "ModelSwitching",
    "SwitchableModel",
    "SystemOneModel",
    "SystemOneSettings",
    "classify",
    "open_system_one",
]


def __getattr__(name: str) -> object:
    # Loading settings works without the TypeSafe SDK.
    match name:
        case "SystemOneModel":
            from .typesafe import SystemOneModel

            return SystemOneModel
        case "open_system_one":
            from .typesafe import open_system_one

            return open_system_one
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

from typing import TYPE_CHECKING

from .profile import VoiceIdSettings, VoiceProfile
from .sample import SpeechSample

if TYPE_CHECKING:
    from .passkey import OwnerPasskey
    from .wespeaker import WeSpeaker

__all__ = [
    "OwnerPasskey",
    "SpeechSample",
    "VoiceIdSettings",
    "VoiceProfile",
    "WeSpeaker",
]


def __getattr__(name: str) -> object:
    if name == "OwnerPasskey":
        from .passkey import OwnerPasskey

        return OwnerPasskey
    if name == "WeSpeaker":
        from .wespeaker import WeSpeaker

        return WeSpeaker
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

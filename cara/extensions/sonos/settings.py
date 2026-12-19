from typing import Annotated, Literal

from pydantic import Field

from cara.audio import AudioOutputSettings
from cara.voice import CommandRule


class SonosRule(CommandRule):
    action: Literal[
        "sonos.pause",
        "sonos.resume",
        "sonos.next",
        "sonos.stop",
        "sonos.louder",
        "sonos.quieter",
    ]


class SonosSettings(AudioOutputSettings):
    """Play through a Sonos speaker as audio clips over the local network."""

    type: Literal["sonos"] = "sonos"
    name: Annotated[str, Field(min_length=1)] = "sonos"
    ip_address: str = Field(min_length=1)
    local_host: str | None = None
    clip_volume_boost: int = Field(default=15, ge=0, le=100)
    clip_prebuffer_seconds: float = Field(default=0.25, ge=0.0)

    @property
    def music_device(self) -> str:
        return f"Sonos at {self.ip_address}"

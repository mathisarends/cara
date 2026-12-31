from typing import Annotated, Literal

from pydantic import Field

from cara.audio import AudioOutputSettings


class SonosSettings(AudioOutputSettings):
    # smelt: ignore[modeling/prefer-str-enum-discriminator] -- each output owns its type, so the audio contract does not list the speakers.
    type: Literal["sonos"] = "sonos"
    name: Annotated[str, Field(min_length=1)] = "sonos"
    ip_address: str = Field(min_length=1)
    local_host: str | None = None
    clip_volume_boost: int = Field(default=15, ge=0, le=100)
    clip_prebuffer_seconds: float = Field(default=0.25, ge=0.0)
    thinking_volume_percent: int = Field(default=75, ge=1, le=100)

    @property
    def music_device(self) -> str:
        return f"Sonos at {self.ip_address}"

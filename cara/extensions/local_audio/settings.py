from typing import Annotated, Literal

from pydantic import Field

from cara.audio.settings import AudioOutputSettings


class LocalOutputSettings(AudioOutputSettings):
    """Play through the default output device of the host's sound system."""

    type: Literal["local"] = "local"
    device_index: int | None = Field(default=None, ge=0)
    name: Annotated[str, Field(min_length=1)] = "local"

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field


class AudioOutputSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: Annotated[str, Field(min_length=1)]
    description: str = ""

    @property
    def music_device(self) -> str:
        return f"Spotify Connect device named {self.name}"

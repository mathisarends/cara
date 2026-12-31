from collections.abc import Mapping
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, StringConstraints

from cara.audio import AudioOutputSettings
from cara.devices import DeviceName

type NodeName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class NodeSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    host: str = "0.0.0.0"
    local_name: DeviceName = "desktop"
    port: int = Field(default=8765, ge=0, le=65_535)
    tokens: Mapping[NodeName, Annotated[SecretStr, Field(min_length=16)]] = Field(
        default_factory=dict
    )


class NodeSpeakerSettings(AudioOutputSettings):
    # smelt: ignore[modeling/prefer-str-enum-discriminator] -- each output owns its type, so the audio contract does not list the speakers.
    type: Literal["node"] = "node"

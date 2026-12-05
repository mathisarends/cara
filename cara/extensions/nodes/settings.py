from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, StringConstraints

from cara.audio import AudioOutputSettings

type NodeName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class NodeSettings(BaseModel):
    """Where Cara listens for her nodes and which of them may connect."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    # Nodes run on other devices, so the hub listens on every interface. It
    # only starts once a node is listed in tokens.
    host: str = "0.0.0.0"
    port: int = Field(default=8765, ge=0, le=65_535)
    # Node name to the token that node presents when it connects.
    tokens: dict[NodeName, Annotated[SecretStr, Field(min_length=16)]] = Field(
        default_factory=dict
    )


class NodeSpeakerSettings(AudioOutputSettings):
    """Play through the speaker of the node called ``name``."""

    type: Literal["node"] = "node"

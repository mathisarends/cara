from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, StringConstraints

from cara.audio import AudioOutputSettings

type NodeName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class NodeSettings(BaseModel):
    """Where Cara listens for her nodes and which of them may connect."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    host: str = "0.0.0.0"
    port: int = Field(default=8765, ge=0, le=65_535)
    tokens: dict[NodeName, Annotated[SecretStr, Field(min_length=16)]] = Field(
        default_factory=dict
    )  # smelt: ignore[pydantic/mutable-field-in-frozen-model] -- only NodeHub and the settings validators use the tokens, and they only read them.


class NodeSpeakerSettings(AudioOutputSettings):
    """Play through the speaker of the node called ``name``."""

    type: Literal["node"] = "node"

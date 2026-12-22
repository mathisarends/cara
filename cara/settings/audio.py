from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from cara.extensions.local_audio import LocalOutputSettings
from cara.extensions.nodes import NodeSpeakerSettings
from cara.extensions.sonos import SonosSettings
from cara.situation import RoomLabel

type AnyAudioOutputSettings = Annotated[
    LocalOutputSettings | SonosSettings | NodeSpeakerSettings,
    Field(discriminator="type"),
]
type BargeInStrategy = Literal["speech", "wake_word"]
type MicrophoneSource = (
    Annotated[int, Field(ge=0, strict=True)] | Literal["node"] | None
)


class AudioSettings(BaseModel):
    """The outputs Cara can speak through and the one she starts with."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    default: str = "local"
    inputs: Annotated[
        dict[RoomLabel, MicrophoneSource],
        Field(min_length=1),
    ] = Field(
        default_factory=lambda: {"local": None}
    )  # smelt: ignore[pydantic/mutable-field-in-frozen-model] -- the settings validators and the microphone setup only read the inputs.
    outputs: Annotated[tuple[AnyAudioOutputSettings, ...], Field(min_length=1)] = (
        LocalOutputSettings(),
    )
    barge_in: BargeInStrategy = "speech"

    @property
    def music_devices(self) -> dict[str, str]:
        return {output.name: output.music_device for output in self.outputs}

    @property
    def node_names(self) -> set[str]:
        microphones = {name for name, source in self.inputs.items() if source == "node"}
        speakers = {
            output.name
            for output in self.outputs
            if isinstance(output, NodeSpeakerSettings)
        }
        return microphones | speakers

    @model_validator(mode="after")
    def _check_names(self) -> Self:
        local_inputs = [source for source in self.inputs.values() if source != "node"]
        if len(set(local_inputs)) != len(local_inputs):
            raise ValueError("audio input device indices must be unique")
        names = [output.name for output in self.outputs]
        duplicates = {name for name in names if names.count(name) > 1}
        if duplicates:
            listed = ", ".join(sorted(duplicates))
            raise ValueError(f"output names must be unique: {listed}")
        if self.default not in names:
            raise ValueError(
                f"default {self.default!r} is not a listed output: {', '.join(names)}"
            )
        return self

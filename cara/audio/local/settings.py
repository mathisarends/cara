from typing import Annotated, Literal, Self

from pydantic import Field, StringConstraints, model_validator

from cara.audio import AudioOutputSettings

type LocalDeviceName = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1)
]


class LocalOutputSettings(AudioOutputSettings):
    # smelt: ignore[modeling/prefer-str-enum-discriminator] -- each output owns its type, so the audio contract does not list the speakers.
    type: Literal["local"] = "local"
    device: LocalDeviceName | None = None
    device_index: int | None = Field(default=None, ge=0)
    name: Annotated[str, Field(min_length=1)] = "local"

    @property
    def selection(self) -> int | str | None:
        return self.device_index if self.device is None else self.device

    @model_validator(mode="after")
    def _check_one_selection(self) -> Self:
        if self.device is not None and self.device_index is not None:
            raise ValueError("give either device or device_index, not both")
        return self

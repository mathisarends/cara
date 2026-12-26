from collections.abc import Mapping
from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from cara.devices import DeviceName


class WebcamSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    device: Annotated[int, Field(ge=0)] = 0
    width: Annotated[int, Field(ge=1)] = 1920
    height: Annotated[int, Field(ge=1)] = 1080
    description: str = Field(default="", max_length=200)


class CameraSettings(WebcamSettings):
    """The camera Cara looks through when asked what she sees.

    ``device`` is the operating system's camera index, 0 for the first camera.
    Cara asks the camera for ``width`` x ``height`` pixels and takes the
    closest resolution it supports. A recording stops by itself after
    ``max_recording_seconds``, even if Cara never ends it.
    """

    name: DeviceName = "webcam"
    additional: Mapping[DeviceName, WebcamSettings] = Field(default_factory=dict)
    max_recording_seconds: Annotated[float, Field(gt=0, le=600)] = 120

    @model_validator(mode="after")
    def _unique_cameras(self) -> Self:
        if self.name in self.additional:
            raise ValueError(f"Duplicate camera name {self.name!r}")
        indices = {self.device}
        for camera in self.additional.values():
            if camera.device in indices:
                raise ValueError(f"Duplicate camera device {camera.device}")
            indices.add(camera.device)
        return self

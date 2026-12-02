from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field


class CameraSettings(BaseModel):
    """The camera Cara looks through when asked what she sees.

    ``device`` is the operating system's camera index, 0 for the first camera.
    Cara asks the camera for ``width`` x ``height`` pixels and takes the
    closest resolution it supports. A recording stops by itself after
    ``max_recording_seconds``, even if Cara never ends it.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    device: Annotated[int, Field(ge=0)] = 0
    width: Annotated[int, Field(ge=1)] = 1920
    height: Annotated[int, Field(ge=1)] = 1080
    max_recording_seconds: Annotated[float, Field(gt=0, le=600)] = 120

from pathlib import Path
from typing import Annotated, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from cara.extensions.automations import AutomationSettings
from cara.extensions.camera import CameraSettings
from cara.extensions.local_audio import LocalOutputSettings
from cara.extensions.memory import DreamingSettings
from cara.extensions.sonos import SonosSettings
from cara.llms import LlmSettings
from cara.threads import ThreadSettings

AnyAudioOutputSettings = Annotated[
    LocalOutputSettings | SonosSettings, Field(discriminator="type")
]


class AudioSettings(BaseModel):
    """The outputs Cara can speak through and the one she starts with."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    default: str = "local"
    outputs: Annotated[tuple[AnyAudioOutputSettings, ...], Field(min_length=1)] = (
        LocalOutputSettings(),
    )

    @model_validator(mode="after")
    def _check_names(self) -> Self:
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


class CaraSettings(BaseModel):
    """Options a user sets in ``cara.yml``; every section has working defaults."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    language: (
        Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[a-z]{2}$")]
        | None
    ) = None
    llms: LlmSettings = Field(default_factory=LlmSettings)
    audio: AudioSettings = Field(default_factory=AudioSettings)
    threads: ThreadSettings = Field(default_factory=ThreadSettings)
    automations: AutomationSettings = Field(default_factory=AutomationSettings)
    dreaming: DreamingSettings = Field(default_factory=DreamingSettings)
    camera: CameraSettings = Field(default_factory=CameraSettings)


def load_settings(path: Path) -> CaraSettings:
    """Read and validate ``cara.yml``. A missing or empty file yields the defaults."""
    try:
        content = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return CaraSettings()
    data = yaml.safe_load(content)
    if data is None:
        return CaraSettings()
    return CaraSettings.model_validate(data)

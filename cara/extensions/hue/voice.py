from typing import Annotated, ClassVar, Literal, Self

from pydantic import StringConstraints, model_validator

from cara.voice import CommandRule


class HueLightsRule(CommandRule):
    action: Literal["hue.on", "hue.off"]


class HueSceneRule(CommandRule):
    placeholders: ClassVar[tuple[str, ...]] = ("{room}", "{scene}")
    action: Literal["hue.scene"]
    scene: (
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)] | None
    ) = None

    @model_validator(mode="after")
    def _check_scene(self) -> Self:
        for phrase in self.phrases:
            if self.scene is None and phrase.count("{scene}") != 1:
                raise ValueError("Use {scene} once per phrase or set a fixed scene")
            if self.scene is not None and "{scene}" in phrase:
                raise ValueError("A fixed scene cannot also use {scene}")
        return self

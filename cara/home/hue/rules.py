from enum import StrEnum
from pathlib import Path
from typing import Annotated, Literal, Self
from uuid import UUID

import yaml
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator

type _Name = Annotated[str, Field(min_length=1)]


class Activity(StrEnum):
    WAKE_WORD = "wake_word"
    LISTENING = "listening"
    TIMEOUT_WARNING = "timeout_warning"
    THINKING = "thinking"
    SPEAKING = "speaking"
    IDLE = "idle"


class LabeledResource(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    label: _Name
    id: Annotated[UUID, Field(strict=False)]


type Selector = _Name | LabeledResource


class TargetKind(StrEnum):
    LIGHT = "light"
    ROOM = "room"


class ActionKind(StrEnum):
    PULSE = "pulse"
    AMBIENT = "ambient"
    FADE_OFF = "fade_off"
    FADE_ON = "fade_on"
    SCENE = "scene"


class _Target(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    target: Selector
    lights: list[Selector] | None = None


class _ControlTarget(_Target):
    kind: Literal[TargetKind.LIGHT, TargetKind.ROOM]

    @model_validator(mode="after")
    def _check_light_filter(self) -> Self:
        if self.lights is not None and self.kind != "room":
            raise ValueError("A lights filter requires a room target")
        return self


class Pulse(_ControlTarget):
    action: Literal[ActionKind.PULSE]


class Ambient(_ControlTarget):
    action: Literal[ActionKind.AMBIENT]


class FadeOff(_ControlTarget):
    action: Literal[ActionKind.FADE_OFF]
    seconds: Annotated[float, Field(ge=0, allow_inf_nan=False)] = 0.3


class _FadeOn(_ControlTarget):
    action: Literal[ActionKind.FADE_ON]
    seconds: Annotated[float, Field(ge=0, allow_inf_nan=False)] = 0.3
    brightness: Annotated[float, Field(gt=0, le=100)] = 60
    color: Annotated[str, Field(pattern=r"^#[0-9a-fA-F]{6}$")] | None = None


class RecallScene(_Target):
    kind: Literal[TargetKind.ROOM]
    action: Literal[ActionKind.SCENE]
    scene: Selector


type LightAction = Pulse | FadeOff | _FadeOn
type StaticAction = LightAction | RecallScene
# smelt: ignore[modeling/discriminator-name-convention] -- users write `action` in ~/.cara/hue.yaml.
type HueAction = Annotated[StaticAction | Ambient, Field(discriminator="action")]
_rules_adapter = TypeAdapter(dict[Activity, list[HueAction]])


def load_rules(path: Path) -> dict[Activity, list[HueAction]]:
    try:
        content = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    rules = _rules_adapter.validate_python(yaml.safe_load(content))
    for activity in (Activity.WAKE_WORD, Activity.TIMEOUT_WARNING, Activity.IDLE):
        if any(isinstance(action, Ambient) for action in rules.get(activity, [])):
            raise ValueError(
                f"Ambient feedback needs a listening, thinking or "
                f"speaking phase, got {activity}"
            )
    return rules

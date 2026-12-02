from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

type Activity = Literal["wake_word", "listening", "thinking", "speaking", "idle"]


class _Target(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    kind: Literal["light", "room"]
    target: Annotated[str, Field(min_length=1)]


class Pulse(_Target):
    action: Literal["pulse"]


class FadeOff(_Target):
    action: Literal["fade_off"]
    seconds: Annotated[float, Field(ge=0, allow_inf_nan=False)] = 0.3


class _FadeOn(_Target):
    action: Literal["fade_on"]
    seconds: Annotated[float, Field(ge=0, allow_inf_nan=False)] = 0.3
    brightness: Annotated[float, Field(gt=0, le=100)] = 60
    color: Annotated[str, Field(pattern=r"^#[0-9a-fA-F]{6}$")] | None = None


type HueAction = Annotated[Pulse | FadeOff | _FadeOn, Field(discriminator="action")]
_rules = TypeAdapter(dict[Activity, list[HueAction]])


def load_actions(path: Path, activity: Activity) -> list[HueAction]:
    try:
        content = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    rules = _rules.validate_python(yaml.safe_load(content))
    return rules.get(activity, [])

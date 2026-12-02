from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

type Activity = Literal["wake_word", "listening", "thinking", "speaking", "idle"]
type TargetKind = Literal["light", "room"]


class _Target(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    kind: TargetKind
    target: Annotated[str, Field(min_length=1)]


class Pulse(_Target):
    action: Literal["pulse"]


class FadeOff(_Target):
    action: Literal["fade_off"]
    seconds: Annotated[float, Field(ge=0, allow_inf_nan=False)] = 0.3


class FadeOn(_Target):
    action: Literal["fade_on"]
    seconds: Annotated[float, Field(ge=0, allow_inf_nan=False)] = 0.3
    brightness: Annotated[float, Field(gt=0, le=100)] = 60
    color: Annotated[str, Field(pattern=r"^#[0-9a-fA-F]{6}$")] | None = None


type HueAction = Annotated[Pulse | FadeOff | FadeOn, Field(discriminator="action")]
_rules = TypeAdapter(dict[Activity, list[HueAction]])


class HueRules:
    def __init__(self, path: Path) -> None:
        self._path = path

    def read(self) -> str:
        try:
            return self._path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return "{}\n"

    def actions(self, activity: Activity) -> list[HueAction]:
        rules = _rules.validate_python(yaml.safe_load(self.read()))
        return rules.get(activity, [])

    def replace(self, content: str) -> None:
        _rules.validate_python(yaml.safe_load(content))
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=self._path.parent) as directory:
            staged = Path(directory) / self._path.name
            staged.write_text(content, encoding="utf-8")
            staged.replace(self._path)

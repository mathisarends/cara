from functools import cache
from pathlib import Path
from typing import Annotated

import yaml
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, TypeAdapter

from cara.extensions.hue import HueLightsRule, HueSceneRule
from cara.extensions.sonos import SonosRule
from cara.voice import CommandRule

type _Rule = Annotated[
    HueLightsRule | HueSceneRule | SonosRule, Field(discriminator="action")
]  # smelt: ignore[pydantic/discriminator-name-convention] -- users write action under fast_path.rules in cara.yml.
type _Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class FastPathSettings(BaseModel):
    """Named overrides for the bundled shortcuts and optional local recognition."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    use_defaults: bool = True
    rules: dict[_Name, _Rule | None] = Field(
        default_factory=dict
    )  # smelt: ignore[pydantic/mutable-field-in-frozen-model] -- enabled_rules is the only reader and merges into a new dict.
    vosk_model: Path | None = None

    def enabled_rules(self) -> tuple[CommandRule, ...]:
        rules = _defaults() | self.rules if self.use_defaults else self.rules
        return tuple(rule for rule in rules.values() if rule is not None)


@cache
def _defaults() -> dict[str, _Rule]:
    content = Path(__file__).with_suffix(".yml").read_text(encoding="utf-8")
    adapter = TypeAdapter(dict[str, _Rule])
    return adapter.validate_python(yaml.safe_load(content))

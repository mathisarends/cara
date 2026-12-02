from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field

from cara.extensions.automations import AutomationSettings
from cara.llms import LlmSettings
from cara.threads import ThreadSettings


class CaraSettings(BaseModel):
    """Options a user sets in ``cara.yml``; every section has working defaults."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    llms: LlmSettings = Field(default_factory=LlmSettings)
    threads: ThreadSettings = Field(default_factory=ThreadSettings)
    automations: AutomationSettings = Field(default_factory=AutomationSettings)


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

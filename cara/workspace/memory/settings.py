from datetime import time

from pydantic import BaseModel, ConfigDict, field_validator


class DreamingSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    dreams_at: time | None = time(3, 0)

    @field_validator("dreams_at", mode="before")
    @classmethod
    def _reject_sexagesimal(cls, value: object) -> object:
        if isinstance(value, int):
            raise ValueError('quote the time, for example "03:00"')
        return value

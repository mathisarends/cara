from datetime import time

from pydantic import BaseModel, ConfigDict, field_validator


class DreamingSettings(BaseModel):
    """When Cara consolidates recent threads into her memory files.

    ``dreams_at`` is a local time. Cara dreams once it has passed, at most once
    a night, and catches up at startup on a night she was not running. ``None``
    disables dreaming.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    dreams_at: time | None = time(3, 0)

    @field_validator("dreams_at", mode="before")
    @classmethod
    def _reject_sexagesimal(cls, value: object) -> object:
        # YAML 1.1 reads an unquoted 3:00 as the base-60 integer 180.
        if isinstance(value, int):
            # Pydantic reports ValueError, not TypeError, as a validation error.
            raise ValueError('quote the time, for example "03:00"')  # noqa: TRY004
        return value

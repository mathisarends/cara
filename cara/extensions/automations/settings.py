from datetime import timedelta
from typing import Annotated

from croniter import croniter
from pydantic import BaseModel, ConfigDict, Field, field_validator


class AutomationSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    # A reminder that fell due while Cara was not running is still delivered
    # this many hours late; after that it counts as missed.
    catch_up_hours: Annotated[float, Field(ge=0)] = 12.0
    # When Cara silently works through HEARTBEAT.md, as a cron expression in the
    # device's time zone. ``None`` disables the heartbeat.
    heartbeat_schedule: str | None = "0 7-22 * * *"

    @field_validator("heartbeat_schedule")
    @classmethod
    def _check_schedule(cls, value: str | None) -> str | None:
        if value is not None and not croniter.is_valid(value):
            raise ValueError(f"{value!r} is not a valid cron expression")
        return value

    @property
    def catch_up(self) -> timedelta:
        return timedelta(hours=self.catch_up_hours)

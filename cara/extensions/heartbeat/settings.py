from croniter import croniter
from pydantic import BaseModel, ConfigDict, field_validator


class HeartbeatSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    # When Cara silently works through HEARTBEAT.md, as a cron expression in the
    # device's time zone. ``None`` disables the heartbeat.
    schedule: str | None = "0 7-22 * * *"

    @field_validator("schedule")
    @classmethod
    def _check_schedule(cls, value: str | None) -> str | None:
        if value is not None and not croniter.is_valid(value):
            raise ValueError(f"{value!r} is not a valid cron expression")
        return value

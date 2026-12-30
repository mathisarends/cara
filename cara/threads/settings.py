from datetime import datetime, time, timedelta
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, field_validator


class ThreadSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    idle_hours: Annotated[float, Field(gt=0)] | None = 4.0
    day_starts_at: time | None = time(4, 0)

    @field_validator("day_starts_at", mode="before")
    @classmethod
    def _reject_sexagesimal(cls, value: object) -> object:
        if isinstance(value, int):
            raise ValueError('quote the time, for example "04:00"')
        return value

    def starts_new_thread(self, last_active: datetime, now: datetime) -> bool:
        if self.idle_hours is not None:
            idle_limit = timedelta(hours=self.idle_hours)
            if now - last_active >= idle_limit:
                return True
        if self.day_starts_at is None:
            return False
        day_start = datetime.combine(now.date(), self.day_starts_at, tzinfo=now.tzinfo)
        if day_start > now:
            day_start -= timedelta(days=1)
        return last_active < day_start

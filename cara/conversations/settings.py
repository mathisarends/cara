from datetime import datetime, time, timedelta
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, field_validator


class ConversationSettings(BaseModel):
    """When a wake word starts a new conversation instead of continuing the last one.

    ``idle_hours`` starts a new conversation after that long without activity.
    ``day_starts_at`` starts one once this local time has passed since the last
    activity, so each morning begins fresh. ``None`` disables a rule; with both
    disabled, Cara always continues the last conversation.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    idle_hours: Annotated[float, Field(gt=0)] | None = 4.0
    day_starts_at: time | None = time(4, 0)

    @field_validator("day_starts_at", mode="before")
    @classmethod
    def _reject_sexagesimal(cls, value: object) -> object:
        # YAML 1.1 reads an unquoted 4:00 as the base-60 integer 240.
        if isinstance(value, int):
            # Pydantic reports ValueError, not TypeError, as a validation error.
            raise ValueError('quote the time, for example "04:00"')  # noqa: TRY004
        return value

    def starts_new_conversation(self, last_active: datetime, now: datetime) -> bool:
        """Whether a conversation last active at ``last_active`` is over at ``now``.

        Both datetimes must be timezone-aware; ``day_starts_at`` is read in the
        timezone of ``now``.
        """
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

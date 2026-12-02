from datetime import timedelta
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field


class AutomationSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    # A reminder that fell due while Cara was not running is still delivered
    # this many hours late; after that it counts as missed.
    catch_up_hours: Annotated[float, Field(ge=0)] = 12.0

    @property
    def catch_up(self) -> timedelta:
        return timedelta(hours=self.catch_up_hours)

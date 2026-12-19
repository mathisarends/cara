from datetime import timedelta
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field


class AutomationSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    catch_up_hours: Annotated[float, Field(ge=0)] = 12.0
    task_time_limit_minutes: Annotated[float, Field(gt=0)] = 15.0
    max_background_tasks: Annotated[int, Field(ge=1)] = 3
    task_question_wait_minutes: Annotated[float, Field(gt=0, le=30)] = 5.0
    task_follow_up_hours: Annotated[float, Field(gt=0)] = 24.0

    @property
    def catch_up(self) -> timedelta:
        return timedelta(hours=self.catch_up_hours)

    @property
    def task_time_limit(self) -> timedelta:
        return timedelta(minutes=self.task_time_limit_minutes)

    @property
    def task_question_wait(self) -> timedelta:
        return timedelta(minutes=self.task_question_wait_minutes)

    @property
    def task_follow_up(self) -> timedelta:
        return timedelta(hours=self.task_follow_up_hours)

from datetime import timedelta
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field


class AutomationSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    # A reminder that fell due while Cara was not running is still delivered
    # this many hours late; after that it counts as missed.
    catch_up_hours: Annotated[float, Field(ge=0)] = 12.0
    # After this many minutes a background task is told to report what it has
    # found so far.
    task_time_limit_minutes: Annotated[float, Field(gt=0)] = 15.0
    # How many background tasks may be waiting or running at once.
    max_background_tasks: Annotated[int, Field(ge=1)] = 3
    # How long a background task waits for the user to answer its question
    # before it goes on with its own assumption. The wait does not count
    # towards the time limit.
    task_question_wait_minutes: Annotated[float, Field(gt=0, le=30)] = 5.0
    # How long after its last work the user can follow up on a background
    # task, which then continues in its session.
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

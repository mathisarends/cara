from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field


class ThreadContinuationSettings(BaseModel):
    """Let a quick model judge whether the user goes on with the last thread.

    Within the time limits of ``threads``, Cara asks the model when the user
    speaks to her after a pause of at least ``ask_after_minutes``. Shorter
    pauses always continue the thread.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    # A listed model that accepts the reasoning effort none.
    model: str = "gpt-6-luna"
    ask_after_minutes: Annotated[float, Field(ge=0)] = 2.0

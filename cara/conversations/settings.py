from pydantic import BaseModel, ConfigDict, Field


class ConversationSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    context_timeout_minutes: float = Field(default=5, gt=0, allow_inf_nan=False)
    max_recent_exchanges: int = Field(default=5, gt=0)

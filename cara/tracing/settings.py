from pydantic import BaseModel, ConfigDict, Field


class TracingSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    endpoint: str | None = None
    project: str = Field(default="cara", min_length=1)
    turn_log: bool = False

    @property
    def enabled(self) -> bool:
        return self.endpoint is not None or self.turn_log

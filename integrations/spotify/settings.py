from pydantic import BaseModel, ConfigDict, Field


class HistorySettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    interval_seconds: int = Field(default=300, ge=1)


class SpotifySettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    history: HistorySettings = Field(default_factory=HistorySettings)

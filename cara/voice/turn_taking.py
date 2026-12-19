from enum import StrEnum
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class EarlyResponse(StrEnum):
    """How far Cara gets ahead once the user has likely finished speaking."""

    OFF = "off"
    PREPARE = "prepare"
    SPECULATE = "speculate"


class TurnTakingSettings(BaseModel):
    """When the user's turn ends and how early Cara prepares her reply."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    early_response: EarlyResponse = EarlyResponse.OFF
    end_confidence: float = Field(default=0.7, ge=0.5, le=0.9)
    likely_end_confidence: float = Field(default=0.5, ge=0.3, le=0.9)
    speech_start_timeout_seconds: float = Field(default=8.0, gt=0.0)

    @property
    def likely_end_threshold(self) -> float | None:
        if self.early_response is EarlyResponse.OFF:
            return None
        return self.likely_end_confidence

    @field_validator("early_response", mode="before")
    @classmethod
    def _read_bare_off(cls, value: object) -> object:
        if value is False:
            return EarlyResponse.OFF
        return value

    @model_validator(mode="after")
    def _check_confidences(self) -> Self:
        if self.likely_end_confidence > self.end_confidence:
            raise ValueError("likely_end_confidence must not exceed end_confidence")
        return self

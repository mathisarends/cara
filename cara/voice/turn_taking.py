from enum import StrEnum
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, model_validator


class EarlyResponse(StrEnum):
    """How far Cara gets ahead once the user has likely finished speaking."""

    # Begin the reply only once the end of the turn is certain.
    OFF = "off"
    # Identify the speaker and start the acknowledgement.
    PREPARE = "prepare"
    # Also start the answer. It plays nothing and runs no tool until the end of
    # the turn is certain, and is withdrawn when the user goes on speaking.
    SPECULATE = "speculate"


class TurnTakingSettings(BaseModel):
    """When the user's turn ends and how early Cara prepares her reply."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    early_response: EarlyResponse = EarlyResponse.OFF
    # How confident the recognizer must be that the user finished speaking
    # before the turn ends. Lower ends turns sooner but cuts the user off more.
    end_confidence: float = Field(default=0.7, ge=0.5, le=0.9)
    # The lower confidence at which the turn has likely ended, which starts the
    # early response. Unused while early_response is off.
    likely_end_confidence: float = Field(default=0.5, ge=0.3, le=0.9)

    @model_validator(mode="after")
    def _check_confidences(self) -> Self:
        if self.likely_end_confidence > self.end_confidence:
            raise ValueError("likely_end_confidence must not exceed end_confidence")
        return self

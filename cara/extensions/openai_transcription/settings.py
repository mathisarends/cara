from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

_LanguageCode = Annotated[
    str, StringConstraints(strip_whitespace=True, pattern=r"^[a-z]{2}$")
]

type TurnEagerness = Literal["low", "medium", "high", "auto"]


class OpenAITranscriptionSettings(BaseModel):
    """The OpenAI model that hears the user's turns and writes them down."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    # An OpenAI transcription model with turn detection, such as gpt-transcribe.
    model: str = Field(default="gpt-transcribe", min_length=1)
    # The language the user speaks, as an ISO 639-1 code. None lets the model
    # detect it, which short commands sometimes get wrong.
    language: _LanguageCode | None = None
    # How soon OpenAI decides that the user has finished: high answers soonest,
    # low waits longest for a pause to end, and auto lets OpenAI choose.
    eagerness: TurnEagerness = "high"

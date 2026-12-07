from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

_LanguageCode = Annotated[
    str, StringConstraints(strip_whitespace=True, pattern=r"^[a-z]{2}$")
]


class OpenAITranscriptionSettings(BaseModel):
    """The OpenAI model that writes each finished turn down again."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    # An OpenAI transcription model, such as gpt-transcribe.
    model: str = Field(default="gpt-transcribe", min_length=1)
    # The language the user speaks, as an ISO 639-1 code. None lets the model
    # detect it, which short commands sometimes get wrong.
    language: _LanguageCode | None = None

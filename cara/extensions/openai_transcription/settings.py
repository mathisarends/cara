from typing import Annotated

from pydantic import BaseModel, ConfigDict, StringConstraints
from vocalbin.openai.realtime import TranscriptionModel, VadEagerness

_LanguageCode = Annotated[
    str, StringConstraints(strip_whitespace=True, pattern=r"^[a-z]{2}$")
]


class OpenAITranscriptionSettings(BaseModel):
    """The OpenAI model that hears the user's turns and writes them down."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    # An OpenAI transcription model with turn detection, such as gpt-transcribe.
    model: TranscriptionModel = "gpt-transcribe"
    # The language the user speaks, as an ISO 639-1 code. None lets the model
    # detect it, which short commands sometimes get wrong.
    language: _LanguageCode | None = None
    # How soon OpenAI decides that the user has finished: high answers soonest,
    # low waits longest for a pause to end, and auto lets OpenAI choose.
    eagerness: VadEagerness = "high"

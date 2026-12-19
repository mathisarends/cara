from typing import Annotated

from pydantic import BaseModel, ConfigDict, StringConstraints
from vocalbin.openai.realtime import TranscriptionModel, VadEagerness

_LanguageCode = Annotated[
    str, StringConstraints(strip_whitespace=True, pattern=r"^[a-z]{2}$")
]


class OpenAITranscriptionSettings(BaseModel):
    """The OpenAI model that hears the user's turns and writes them down."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    model: TranscriptionModel = "gpt-transcribe"
    language: _LanguageCode | None = None
    eagerness: VadEagerness = "high"

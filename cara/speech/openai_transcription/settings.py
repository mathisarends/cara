from typing import Annotated

from pydantic import BaseModel, ConfigDict, StringConstraints
from vocalbin.openai.live import Eagerness, LiveModel, NoiseReduction

type _LanguageCode = Annotated[
    str, StringConstraints(strip_whitespace=True, pattern=r"^[a-z]{2}$")
]


class OpenAITranscriptionSettings(BaseModel):
    """The OpenAI model that hears the user's turns and writes them down."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    model: LiveModel = "gpt-transcribe"
    language: _LanguageCode | None = None
    noise_reduction: NoiseReduction | None = "far_field"
    eagerness: Eagerness = "high"

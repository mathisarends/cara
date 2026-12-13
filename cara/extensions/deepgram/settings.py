from typing import Annotated, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

_ENGLISH_ONLY_STT_MODEL = "flux-general-en"

_LanguageCode = Annotated[
    str, StringConstraints(strip_whitespace=True, pattern=r"^[a-z]{2}$")
]
_Keyterm = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class DeepgramSettings(BaseModel):
    """The Deepgram models Cara listens and speaks with."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    # The Flux model that recognizes what the user says.
    stt_model: str = Field(default="flux-general-multi", min_length=1)
    # The languages the user speaks, as ISO 639-1 codes. They steer the
    # multilingual model toward them; None lets it detect the language freely.
    stt_languages: Annotated[tuple[_LanguageCode, ...], Field(min_length=1)] | None = (
        None
    )
    # Names and phrases to favor during speech recognition.
    stt_keyterms: tuple[_Keyterm, ...] = ()
    # The Aura or Flux voice Cara speaks with. Pick one in her reply language.
    tts_model: str = Field(default="aura-2-viktoria-de", min_length=1)

    @model_validator(mode="after")
    def _check_stt_languages(self) -> Self:
        if self.stt_languages is not None and self.stt_model == _ENGLISH_ONLY_STT_MODEL:
            raise ValueError(
                f"stt_languages need a multilingual stt_model, not {_ENGLISH_ONLY_STT_MODEL}"
            )
        return self

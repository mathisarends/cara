from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, model_validator

from cara.extensions.acknowledgement_clips import ClipPhrases, packaged_phrases

# How Cara acknowledges a request: phrased has a model write a sentence for it,
# clips has a model sort it and plays a stock phrase synthesized ahead of time.
type AcknowledgementStyle = Literal["phrased", "clips"]


class AcknowledgementSettings(BaseModel):
    """What Cara says while she works on a request, before her answer.

    ``model`` is a listed model that accepts the reasoning effort none.
    ``phrases`` replaces the stock phrases of the clips style, which otherwise
    come with Cara for her reply language. Without a ``style``, Cara plays
    clips wherever she has phrases and phrases a sentence elsewhere.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    style: AcknowledgementStyle | None = None
    model: str = "gpt-6-luna"
    phrases: ClipPhrases | None = None

    def style_for(self, language: str | None) -> AcknowledgementStyle:
        """The style Cara acknowledges with when she replies in ``language``."""
        if self.style is not None:
            return self.style
        if self.phrases is not None or packaged_phrases(language) is not None:
            return "clips"
        return "phrased"

    @model_validator(mode="after")
    def _check_phrases(self) -> Self:
        if self.phrases is not None and self.style == "phrased":
            raise ValueError("acknowledgement phrases need the clips style")
        return self

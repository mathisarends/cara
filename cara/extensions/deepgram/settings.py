from pydantic import BaseModel, ConfigDict, Field


class DeepgramSettings(BaseModel):
    """The Deepgram models Cara listens and speaks with."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    # The Flux model that recognizes what the user says.
    stt_model: str = Field(default="flux-general-multi", min_length=1)
    # The Aura or Flux voice Cara speaks with. Pick one in her reply language.
    tts_model: str = Field(default="aura-2-viktoria-de", min_length=1)

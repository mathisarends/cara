from harnessed.integrations.openai_live import Voice, VoiceModel
from pydantic import BaseModel, ConfigDict


class OpenAILiveSettings(BaseModel):
    """Let GPT-Live conduct the conversation and delegate work to Cara."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    model: VoiceModel = VoiceModel.GPT_LIVE_1_2
    voice: Voice = Voice.JUNI

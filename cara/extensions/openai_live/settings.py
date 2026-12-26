from enum import StrEnum
from typing import Literal

from harnessed.integrations.openai_live import Voice, VoiceModel
from pydantic import BaseModel, ConfigDict, Field


class LiveTransport(StrEnum):
    WEBSOCKET = "websocket"
    WEBRTC = "webrtc"


class OpenAILiveSettings(BaseModel):
    """Let GPT-Live conduct the conversation and delegate work to Cara."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    model: VoiceModel = VoiceModel.GPT_LIVE_1_2
    voice: Voice = Voice.JUNI
    transport: LiveTransport = LiveTransport.WEBSOCKET
    speech_eagerness: Literal["low", "medium", "high"] = "medium"
    acknowledgement_delay_ms: int = Field(default=400, ge=0)

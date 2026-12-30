from enum import StrEnum
from typing import Literal, Self

from harnessed.openai_live import Voice, VoiceModel
from pydantic import BaseModel, ConfigDict, Field, model_validator


class LiveTransport(StrEnum):
    WEBSOCKET = "websocket"
    WEBRTC = "webrtc"


class CustomVoice(BaseModel):
    """A saved GPT-Live voice from the OpenAI project."""

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    id: str = Field(min_length=1)


class OpenAILiveSettings(BaseModel):
    """Let GPT-Live conduct the conversation and delegate work to Cara."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    model: VoiceModel = VoiceModel.GPT_LIVE_1_2
    voice: Voice | CustomVoice = Voice.JUNI
    video: bool = False
    transport: LiveTransport = Field(
        default_factory=lambda data: (
            LiveTransport.WEBRTC if data["video"] else LiveTransport.WEBSOCKET
        )
    )
    speech_eagerness: Literal["low", "medium", "high"] = "medium"
    acknowledgement_delay_ms: int = Field(default=800, ge=0)
    speech_start_timeout_seconds: float = Field(default=8.0, gt=0.0)

    @model_validator(mode="after")
    def _check_video(self) -> Self:
        if self.video and self.transport is not LiveTransport.WEBRTC:
            raise ValueError("openai_live.video requires transport: webrtc")
        if self.video and self.model is not VoiceModel.GPT_LIVE_1_2:
            raise ValueError("openai_live.video requires model: gpt-live-1.2")
        return self

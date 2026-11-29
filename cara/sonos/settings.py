from pydantic import BaseModel, ConfigDict, Field


class SonosSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    ip_address: str = Field(min_length=1)
    local_host: str | None = None
    # Speech carries less energy than music, so clips play above the speaker's
    # own volume rather than at it.
    clip_volume_boost: int = Field(default=15, ge=0, le=100)
    # Start with enough synthesized audio to absorb TTS and network jitter
    # without adding noticeable latency before Sonos fetches the stream.
    clip_prebuffer_seconds: float = Field(default=0.25, ge=0.0)

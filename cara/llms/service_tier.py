from typing import Literal

type ServiceTier = Literal["auto", "default", "flex", "priority", "fast", "ultrafast"]

SERVICE_TIER_SETTING = "openai_service_tier"


def takes_service_tier(model: str) -> bool:
    provider, _, _ = model.partition(":")
    return provider == _OPENAI_PROVIDER


_OPENAI_PROVIDER = "openai"

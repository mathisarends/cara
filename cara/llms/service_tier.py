from typing import Literal

# How OpenAI processes a request. priority is the older name of fast.
type ServiceTier = Literal["auto", "default", "flex", "priority", "fast", "ultrafast"]

# The model setting that carries the tier.
SERVICE_TIER_SETTING = "openai_service_tier"


def takes_service_tier(model: str) -> bool:
    """Whether ``model``, a Pydantic AI identifier, runs on the OpenAI API.

    Cara sends tiers only there, not to the Codex backend or other providers.
    """
    provider, _, _ = model.partition(":")
    return provider == _OPENAI_PROVIDER


_OPENAI_PROVIDER = "openai"

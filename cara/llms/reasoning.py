from typing import Literal, cast

from pydantic_ai.profiles.openai import OpenAIModelProfile
from pydantic_ai.providers.openai import OpenAIProvider
from pydantic_ai.providers.openai_codex import OpenAICodexProvider

type ReasoningEffort = Literal[
    "none", "minimal", "low", "medium", "high", "xhigh", "max"
]

# The model setting that carries the effort for both providers.
REASONING_EFFORT_SETTING = "openai_reasoning_effort"
# The model setting that asks OpenAI for a service tier, such as priority
# processing: faster tokens at a higher price per token.
SERVICE_TIER_SETTING = "openai_service_tier"

_PROFILES = {
    "openai": OpenAIProvider.model_profile,
    "openai-codex": OpenAICodexProvider.model_profile,
}


def reasoning_effort_error(
    model: str, efforts: tuple[ReasoningEffort, ...]
) -> str | None:
    """Explain why ``model`` rejects some of ``efforts``, or return ``None``.

    ``model`` is a Pydantic AI identifier. The check reads the model profile
    that Pydantic AI keeps for each OpenAI model, so it needs no network.
    """
    provider, _, model_name = model.partition(":")
    model_profile = _PROFILES.get(provider)
    if model_profile is None:
        supported = ", ".join(f"{name}:" for name in _PROFILES)
        return f"reasoning efforts work only with {supported} models"
    profile = cast(OpenAIModelProfile, model_profile(model_name) or {})
    if not profile.get("supports_thinking", False):
        return f"{model} does not reason, so it takes no reasoning efforts"
    rejected = [effort for effort in efforts if not _accepts(profile, effort)]
    if not rejected:
        return None
    return f"{model} does not accept reasoning effort {', '.join(rejected)}"


def _accepts(profile: OpenAIModelProfile, effort: ReasoningEffort) -> bool:
    pinned = profile.get("openai_reasoning_efforts")
    if pinned is not None:
        return effort in pinned
    if effort == "none":
        return profile.get("openai_supports_reasoning_effort_none", False)
    if effort == "minimal":
        return profile.get("openai_supports_minimal_reasoning_effort", True)
    return True

from typing import Annotated, Self

from pydantic import (
    AnyHttpUrl,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

from .reasoning import ReasoningEffort, reasoning_effort_error


def _duplicates(values: tuple[str, ...]) -> str:
    duplicates = {value for value in values if values.count(value) > 1}
    return ", ".join(sorted(duplicates))


class LlmOption(BaseModel):
    """One language model Cara can run on.

    ``model`` is a Pydantic AI identifier: ``openai:<model>`` bills the OpenAI
    API key in ``OPENAI_API_KEY``, ``openai-codex:<model>`` uses the Codex CLI
    login of this device. ``max_context_window`` is the most tokens the model
    accepts. Cara compacts older history once the input plus the reserved
    output reaches ``compact_at`` tokens, which keeps her well below a large
    window.

    ``reasoning_efforts`` lists the efforts Cara may choose for this model and
    ``reasoning_effort`` the one she starts with. Without a list the provider
    decides how much the model reasons. Validation rejects an effort that
    Pydantic AI's profile of the model does not accept.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: Annotated[str, Field(min_length=1)]
    model: Annotated[str, Field(pattern=r"^[\w.-]+:.+$")]
    max_context_window: Annotated[int, Field(ge=1)]
    compact_at: Annotated[int, Field(ge=1)]
    description: str = ""
    reasoning_efforts: tuple[ReasoningEffort, ...] = ()
    reasoning_effort: ReasoningEffort | None = None

    @model_validator(mode="after")
    def _check_compaction(self) -> Self:
        if self.compact_at > self.max_context_window:
            raise ValueError(
                f"compact_at {self.compact_at} exceeds max_context_window "
                f"{self.max_context_window}"
            )
        return self

    @model_validator(mode="after")
    def _check_reasoning(self) -> Self:
        if not self.reasoning_efforts:
            if self.reasoning_effort is not None:
                raise ValueError("list reasoning_effort under reasoning_efforts")
            return self
        duplicates = _duplicates(self.reasoning_efforts)
        if duplicates:
            raise ValueError(f"reasoning efforts must be unique: {duplicates}")
        if self.reasoning_effort not in self.reasoning_efforts:
            choices = ", ".join(self.reasoning_efforts)
            raise ValueError(f"set reasoning_effort to one of {choices}")
        error = reasoning_effort_error(self.model, self.reasoning_efforts)
        if error is not None:
            raise ValueError(error)
        return self


# Compacting long before a million-token window keeps requests fast and cheap.
_COMPACT_AT = 200_000

_GPT_6_EFFORTS: tuple[ReasoningEffort, ...] = ("low", "medium", "high", "xhigh", "max")
# GPT-6.1 Terra and GPT-6 Luna can also skip reasoning.
_OPTIONAL_REASONING_EFFORTS: tuple[ReasoningEffort, ...] = ("none", *_GPT_6_EFFORTS)

_DEFAULT_MODELS = (
    LlmOption(
        name="gpt-6.2-sol",
        model="openai:gpt-6.2-sol",
        max_context_window=1_050_000,
        compact_at=_COMPACT_AT,
        description="Most capable, for hard questions. OpenAI API.",
        reasoning_efforts=_GPT_6_EFFORTS,
        reasoning_effort="low",
    ),
    LlmOption(
        name="gpt-6.1-terra",
        model="openai:gpt-6.1-terra",
        max_context_window=1_050_000,
        compact_at=_COMPACT_AT,
        description="Balanced speed and capability. OpenAI API.",
        reasoning_efforts=_OPTIONAL_REASONING_EFFORTS,
        reasoning_effort="low",
    ),
    LlmOption(
        name="gpt-6-luna",
        model="openai:gpt-6-luna",
        max_context_window=1_050_000,
        compact_at=_COMPACT_AT,
        description="Fastest, for everyday requests. OpenAI API.",
        reasoning_efforts=_OPTIONAL_REASONING_EFFORTS,
        reasoning_effort="low",
    ),
    LlmOption(
        name="codex-gpt-6.2-sol",
        model="openai-codex:gpt-6.2-sol",
        max_context_window=500_000,
        compact_at=_COMPACT_AT,
        description="Most capable, for hard questions. Codex subscription.",
        reasoning_efforts=_GPT_6_EFFORTS,
        reasoning_effort="low",
    ),
    LlmOption(
        name="codex-gpt-6.1-terra",
        model="openai-codex:gpt-6.1-terra",
        max_context_window=500_000,
        compact_at=_COMPACT_AT,
        description="Balanced speed and capability. Codex subscription.",
        reasoning_efforts=_OPTIONAL_REASONING_EFFORTS,
        reasoning_effort="low",
    ),
    LlmOption(
        name="codex-gpt-6-luna",
        model="openai-codex:gpt-6-luna",
        max_context_window=272_000,
        compact_at=_COMPACT_AT,
        description="Fastest, for everyday requests. Codex subscription.",
        reasoning_efforts=_OPTIONAL_REASONING_EFFORTS,
        reasoning_effort="low",
    ),
)


class LlmSettings(BaseModel):
    """The models Cara can switch between and the one she starts with."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    default: str = "gpt-6-luna"
    models: Annotated[tuple[LlmOption, ...], Field(min_length=1)] = _DEFAULT_MODELS

    def check_quick_model(self, name: str, role: str) -> None:
        """Reject ``name`` unless it is a listed model that can skip reasoning.

        Quick side decisions, such as ``role``, run without reasoning, so the
        model must accept the effort none or list no efforts.
        """
        names = tuple(option.name for option in self.models)
        if name not in names:
            listed = ", ".join(names)
            raise ValueError(
                f"{role} model {name!r} is not a listed model; set it to one of {listed}"
            )
        option = self.models[names.index(name)]
        if option.reasoning_efforts and "none" not in option.reasoning_efforts:
            raise ValueError(
                f"{role} model {name!r} must allow the reasoning effort none"
            )

    @model_validator(mode="after")
    def _check_names(self) -> Self:
        names = tuple(option.name for option in self.models)
        duplicates = _duplicates(names)
        if duplicates:
            raise ValueError(f"model names must be unique: {duplicates}")
        if self.default not in names:
            listed = ", ".join(names)
            raise ValueError(
                f"default {self.default!r} is not a listed model: {listed}"
            )
        return self


class SystemOneSettings(BaseModel):
    """Connection settings for a model that answers named System One questions."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    model: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)] = (
        "jev-latest"
    )
    base_url: AnyHttpUrl | None = None

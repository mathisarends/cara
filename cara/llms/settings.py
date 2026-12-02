from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from cara.llms.reasoning import ReasoningEffort, reasoning_effort_error


def _duplicates(values: tuple[str, ...]) -> str:
    return ", ".join(sorted({value for value in values if values.count(value) > 1}))


class LlmOption(BaseModel):
    """One language model Cara can run on.

    ``model`` is a Pydantic AI identifier: ``openai:<model>`` bills the OpenAI
    API key in ``OPENAI_API_KEY``, ``openai-codex:<model>`` uses the Codex CLI
    login of this device. Compaction is measured against ``context_window``.

    ``reasoning_efforts`` lists the efforts Cara may choose for this model and
    ``reasoning_effort`` the one she starts with. Without a list the provider
    decides how much the model reasons. Validation rejects an effort that
    Pydantic AI's profile of the model does not accept.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: Annotated[str, Field(min_length=1)]
    model: Annotated[str, Field(pattern=r"^[\w.-]+:.+$")]
    context_window: Annotated[int, Field(ge=1)]
    description: str = ""
    reasoning_efforts: tuple[ReasoningEffort, ...] = ()
    reasoning_effort: ReasoningEffort | None = None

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


_GPT_6_EFFORTS: tuple[ReasoningEffort, ...] = ("low", "medium", "high", "xhigh", "max")
# GPT-6.1 Terra and GPT-6 Luna can also skip reasoning.
_OPTIONAL_REASONING_EFFORTS: tuple[ReasoningEffort, ...] = ("none", *_GPT_6_EFFORTS)

_DEFAULT_MODELS = (
    LlmOption(
        name="gpt-6.2-sol",
        model="openai:gpt-6.2-sol",
        context_window=1_050_000,
        description="Most capable, for hard questions. OpenAI API.",
        reasoning_efforts=_GPT_6_EFFORTS,
        reasoning_effort="low",
    ),
    LlmOption(
        name="gpt-6.1-terra",
        model="openai:gpt-6.1-terra",
        context_window=1_050_000,
        description="Balanced speed and capability. OpenAI API.",
        reasoning_efforts=_OPTIONAL_REASONING_EFFORTS,
        reasoning_effort="low",
    ),
    LlmOption(
        name="gpt-6-luna",
        model="openai:gpt-6-luna",
        context_window=1_050_000,
        description="Fastest, for everyday requests. OpenAI API.",
        reasoning_efforts=_OPTIONAL_REASONING_EFFORTS,
        reasoning_effort="low",
    ),
    LlmOption(
        name="codex-gpt-6.2-sol",
        model="openai-codex:gpt-6.2-sol",
        context_window=500_000,
        description="Most capable, for hard questions. Codex subscription.",
        reasoning_efforts=_GPT_6_EFFORTS,
        reasoning_effort="low",
    ),
    LlmOption(
        name="codex-gpt-6.1-terra",
        model="openai-codex:gpt-6.1-terra",
        context_window=500_000,
        description="Balanced speed and capability. Codex subscription.",
        reasoning_efforts=_OPTIONAL_REASONING_EFFORTS,
        reasoning_effort="low",
    ),
    LlmOption(
        name="codex-gpt-6-luna",
        model="openai-codex:gpt-6-luna",
        context_window=272_000,
        description="Fastest, for everyday requests. Codex subscription.",
        reasoning_efforts=_OPTIONAL_REASONING_EFFORTS,
        reasoning_effort="low",
    ),
)


class LlmSettings(BaseModel):
    """The models Cara can switch between and the one she starts with.

    Compaction summarizes older history once the input plus the reserved
    output reaches ``compact_at`` of the current model's context window.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    default: str = "gpt-6-luna"
    compact_at: Annotated[float, Field(gt=0, le=1)] = 0.8
    models: Annotated[tuple[LlmOption, ...], Field(min_length=1)] = _DEFAULT_MODELS

    @model_validator(mode="after")
    def _check_names(self) -> Self:
        names = tuple(option.name for option in self.models)
        duplicates = _duplicates(names)
        if duplicates:
            raise ValueError(f"model names must be unique: {duplicates}")
        if self.default not in names:
            raise ValueError(
                f"default {self.default!r} is not a listed model: {', '.join(names)}"
            )
        return self

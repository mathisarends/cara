from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator


class LlmOption(BaseModel):
    """One language model Cara can run on.

    ``model`` is a Pydantic AI identifier: ``openai:<model>`` bills the OpenAI
    API key in ``OPENAI_API_KEY``, ``openai-codex:<model>`` uses the Codex CLI
    login of this device. Compaction is measured against ``context_window``.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: Annotated[str, Field(min_length=1)]
    model: Annotated[str, Field(pattern=r"^[\w.-]+:.+$")]
    context_window: Annotated[int, Field(ge=1)]
    description: str = ""


_DEFAULT_MODELS = (
    LlmOption(
        name="gpt-6.2-sol",
        model="openai:gpt-6.2-sol",
        context_window=1_050_000,
        description="Most capable, for hard questions. OpenAI API.",
    ),
    LlmOption(
        name="gpt-6.1-terra",
        model="openai:gpt-6.1-terra",
        context_window=1_050_000,
        description="Balanced speed and capability. OpenAI API.",
    ),
    LlmOption(
        name="gpt-6-luna",
        model="openai:gpt-6-luna",
        context_window=1_050_000,
        description="Fastest, for everyday requests. OpenAI API.",
    ),
    LlmOption(
        name="codex-gpt-6.2-sol",
        model="openai-codex:gpt-6.2-sol",
        context_window=500_000,
        description="Most capable, for hard questions. Codex subscription.",
    ),
    LlmOption(
        name="codex-gpt-6.1-terra",
        model="openai-codex:gpt-6.1-terra",
        context_window=500_000,
        description="Balanced speed and capability. Codex subscription.",
    ),
    LlmOption(
        name="codex-gpt-6-luna",
        model="openai-codex:gpt-6-luna",
        context_window=272_000,
        description="Fastest, for everyday requests. Codex subscription.",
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
        names = [option.name for option in self.models]
        duplicates = sorted({name for name in names if names.count(name) > 1})
        if duplicates:
            raise ValueError(f"model names must be unique: {', '.join(duplicates)}")
        if self.default not in names:
            raise ValueError(
                f"default {self.default!r} is not a listed model: {', '.join(names)}"
            )
        return self

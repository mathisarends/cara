from typing import Annotated

from harnessed import Plugin, tool
from harnessed.errors import ConfigError
from harnessed.tools import ToolError, ToolParameter
from pydantic import BaseModel

from .reasoning import ReasoningEffort
from .settings import LlmOption
from .switchable import SwitchableModel

_INSTRUCTIONS = (
    "You can switch the language model you run on and how much it reasons. "
    "Use list_models to see the models and their reasoning efforts, and "
    "switch_model when the user asks for another model or more or less "
    "reasoning: more for a hard question, less for faster answers. The switch "
    "applies from your next response on and lasts until Cara restarts."
)


class LlmChoice(BaseModel):
    name: str
    description: str
    max_context_window: int
    compact_at: int
    reasoning_efforts: list[ReasoningEffort]
    # The current effort of the selected model, otherwise its configured one.
    reasoning_effort: ReasoningEffort | None
    selected: bool


class ModelSwitching(Plugin):
    """Let Cara list the configured models and switch model or reasoning effort."""

    def __init__(self, switchable_model: SwitchableModel) -> None:
        super().__init__()
        self._switchable_model = switchable_model

    def instructions(self) -> str:
        return _INSTRUCTIONS

    @tool(readonly=True)
    async def list_models(self) -> list[LlmChoice]:
        """List the models you can switch to and mark the one you run on."""
        return [self._choice(option) for option in self._switchable_model.options]

    def _model_names(self) -> tuple[str, ...]:
        return tuple(option.name for option in self._switchable_model.options)

    @tool
    async def switch_model(
        self,
        name: Annotated[str | None, ToolParameter(choices=_model_names)] = None,
        reasoning_effort: ReasoningEffort | None = None,
    ) -> LlmChoice:
        """Run on the model called name, at reasoning_effort, as list_models shows.

        Omit name to change only the reasoning effort of the current model.
        Omit reasoning_effort to use the configured effort of the new model.
        """
        if name is None and reasoning_effort is None:
            raise ToolError("Give a model name, a reasoning effort or both")
        if name is None:
            name = self._switchable_model.selected.name
        try:
            option = self._switchable_model.select(name, reasoning_effort)
        except KeyError as error:
            raise ToolError(f"No model is called {name}; use list_models") from error
        # ConfigError is a ValueError, so it needs to come first.
        except ConfigError as error:
            raise ToolError(f"Cannot switch to {name}: {error}") from error
        except ValueError as error:
            raise ToolError(f"Choose another reasoning effort: {error}") from error
        return self._choice(option)

    def _choice(self, option: LlmOption) -> LlmChoice:
        selected = option.name == self._switchable_model.selected.name
        reasoning_effort = (
            self._switchable_model.reasoning_effort
            if selected
            else option.reasoning_effort
        )
        return LlmChoice(
            name=option.name,
            description=option.description,
            max_context_window=option.max_context_window,
            compact_at=option.compact_at,
            reasoning_efforts=list(option.reasoning_efforts),
            reasoning_effort=reasoning_effort,
            selected=selected,
        )

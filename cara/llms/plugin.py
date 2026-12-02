from harnessed import Plugin, SystemPrompt, tool
from harnessed.errors import ConfigError
from harnessed.tools import ToolError
from pydantic import BaseModel

from cara.llms.settings import LlmOption
from cara.llms.switchable import SwitchableModel

_INSTRUCTIONS = (
    "You can switch the language model you run on. Use list_models to see "
    "the choices and switch_model when the user asks for another model, for "
    "example a more capable one for a hard question or a faster one. The "
    "switch applies from your next response on and lasts until Cara restarts."
)


class LlmChoice(BaseModel):
    name: str
    description: str
    context_window: int
    selected: bool


class ModelSwitching(Plugin):
    """Let Cara list the configured models and switch between them."""

    def __init__(self, switchable_model: SwitchableModel) -> None:
        super().__init__()
        self._switchable_model = switchable_model

    def instructions(self) -> SystemPrompt:
        return SystemPrompt(_INSTRUCTIONS)

    @tool(readonly=True)
    async def list_models(self) -> list[LlmChoice]:
        """List the models you can switch to and mark the one you run on."""
        return [self._choice(option) for option in self._switchable_model.options]

    @tool
    async def switch_model(self, name: str) -> LlmChoice:
        """Run on the model called name, as list_models shows it."""
        try:
            option = self._switchable_model.select(name)
        except KeyError as error:
            raise ToolError(f"No model is called {name}; use list_models") from error
        except ConfigError as error:
            raise ToolError(f"Cannot switch to {name}: {error}") from error
        return self._choice(option)

    def _choice(self, option: LlmOption) -> LlmChoice:
        selected = option.name == self._switchable_model.selected.name
        return LlmChoice(
            name=option.name,
            description=option.description,
            context_window=option.context_window,
            selected=selected,
        )

from collections.abc import Callable, Iterable
from contextlib import AbstractAsyncContextManager
from dataclasses import replace

from harnessed.errors import ConfigError
from harnessed.models import (
    AssistantMessage,
    GenerationSettings,
    Message,
    Model,
    ModelInfo,
    ModelRequest,
    ModelResponse,
    ModelStream,
)
from harnessed.models.pydantic_ai import PydanticAIModel
from pydantic_ai.models.openai_codex import OpenAICodexModel
from pydantic_ai.providers.openai_codex import OpenAICodexProvider

from cara.llms.codex import CodexCliCredentials, codex_auth_path
from cara.llms.settings import LlmOption

_CODEX_PROVIDER = "openai-codex"


def create_model(option: LlmOption) -> Model:
    """Build the model ``option`` names, with its configured context window."""
    provider, _, model_name = option.model.partition(":")
    if provider != _CODEX_PROVIDER:
        return PydanticAIModel(option.model, context_window=option.context_window)
    auth_path = codex_auth_path()
    if not auth_path.is_file():
        raise ConfigError(f"No Codex login at {auth_path}. Run `codex login` first.")
    credentials = CodexCliCredentials(auth_path)
    codex_provider = OpenAICodexProvider(credential_source=credentials)
    codex_model = OpenAICodexModel(model_name, provider=codex_provider)
    return PydanticAIModel(codex_model, context_window=option.context_window)


class SwitchableModel:
    """The model Cara runs on, which she can switch to another listed one.

    Harnessed looks up the session model before every model request, so a
    switch applies from the next request on, also within the current turn.
    The selected model's context window drives compaction. Each model is built
    when it is first selected, so a missing login or API key of an unused
    model does not stop Cara.

    A model replays only the signed provider state of its own responses, such
    as encrypted reasoning. Requests therefore drop that state from answers of
    another model, which keep their text and tool calls. This also covers a
    thread that continues after the default model changed.
    """

    def __init__(
        self,
        options: Iterable[LlmOption],
        default: str,
        *,
        model_factory: Callable[[LlmOption], Model] = create_model,
    ) -> None:
        self._options = {option.name: option for option in options}
        self._model_factory = model_factory
        self._models: dict[str, Model] = {}
        self._selected = self._option(default)
        self._current = self._model(self._selected)

    @property
    def options(self) -> tuple[LlmOption, ...]:
        return tuple(self._options.values())

    @property
    def selected(self) -> LlmOption:
        return self._selected

    def select(self, name: str) -> LlmOption:
        """Run on the model called ``name`` from the next model request on.

        Raises ``KeyError`` for an unlisted name and ``ConfigError`` when the
        model cannot be built; the selection stays unchanged in both cases.
        """
        option = self._option(name)
        self._current = self._model(option)
        self._selected = option
        return option

    @property
    def info(self) -> ModelInfo:
        return self._current.info

    @property
    def settings(self) -> GenerationSettings:
        return self._current.settings

    async def request(self, request: ModelRequest) -> ModelResponse:
        replayable = _replayable(request, self._current.info)
        return await self._current.request(replayable)

    def stream(self, request: ModelRequest) -> AbstractAsyncContextManager[ModelStream]:
        replayable = _replayable(request, self._current.info)
        return self._current.stream(replayable)

    def _option(self, name: str) -> LlmOption:
        option = self._options.get(name)
        if option is None:
            raise KeyError(name)
        return option

    def _model(self, option: LlmOption) -> Model:
        model = self._models.get(option.name)
        if model is None:
            model = self._model_factory(option)
            self._models[option.name] = model
        return model


def _replayable(request: ModelRequest, info: ModelInfo) -> ModelRequest:
    messages = tuple(
        _without_foreign_state(message, info) for message in request.messages
    )
    return replace(request, messages=messages)


def _without_foreign_state(message: Message, info: ModelInfo) -> Message:
    if not isinstance(message, AssistantMessage) or message.provider_state is None:
        return message
    state = message.provider_state
    if state.provider == info.provider and state.model == info.name:
        return message
    return replace(message, provider_state=None)

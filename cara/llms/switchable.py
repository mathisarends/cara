from collections.abc import Callable, Iterable
from contextlib import AbstractAsyncContextManager
from dataclasses import replace

from harnessed.context import ContextState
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

from .codex import CodexCliCredentials, codex_auth_path
from .reasoning import REASONING_EFFORT_SETTING, ReasoningEffort
from .service_tier import SERVICE_TIER_SETTING, ServiceTier, takes_service_tier
from .settings import LlmOption


def _create_model(option: LlmOption) -> Model:
    """Build the model ``option`` names, with its configured context window."""
    provider, _, model_name = option.model.partition(":")
    if provider != _CODEX_PROVIDER:
        return PydanticAIModel(option.model, context_window=option.max_context_window)
    auth_path = codex_auth_path()
    if not auth_path.is_file():
        raise ConfigError(f"No Codex login at {auth_path}. Run `codex login` first.")
    credentials = CodexCliCredentials(auth_path)
    codex_provider = OpenAICodexProvider(credential_source=credentials)
    codex_model = OpenAICodexModel(model_name, provider=codex_provider)
    return PydanticAIModel(codex_model, context_window=option.max_context_window)


_CODEX_PROVIDER = "openai-codex"


class SwitchableModel:
    """The model Cara runs on, which she can switch to another listed one.

    Harnessed looks up the session model before every model request, so a
    switch applies from the next request on, also within the current turn.
    The selected model's ``compact_at`` decides when to compact. Each model is built
    when it is first selected, so a missing login or API key of an unused
    model does not stop Cara.

    Each request carries the selected reasoning effort. A switch to another
    model starts at that model's configured effort unless it names one.

    A model replays only the signed provider state of its own responses, such
    as encrypted reasoning. Requests therefore drop that state from answers of
    another model, which keep their text and tool calls. This also covers a
    thread that continues after the default model changed.

    Requests to an ``openai:`` model also carry its service tier, or
    ``service_tier`` when the model sets none.
    """

    def __init__(
        self,
        options: Iterable[LlmOption],
        default: str,
        *,
        model_factory: Callable[[LlmOption], Model] = _create_model,
        service_tier: ServiceTier | None = None,
    ) -> None:
        self._options = {option.name: option for option in options}
        self._service_tier = service_tier
        self._model_factory = model_factory
        self._models: dict[str, Model] = {}
        self._selected = self._option(default)
        self._current = self.model_for(default)
        self._reasoning_effort: ReasoningEffort | None = self._selected.reasoning_effort

    @property
    def options(self) -> tuple[LlmOption, ...]:
        return tuple(self._options.values())

    @property
    def selected(self) -> LlmOption:
        return self._selected

    @property
    def reasoning_effort(self) -> ReasoningEffort | None:
        return self._reasoning_effort

    def select(
        self, name: str, reasoning_effort: ReasoningEffort | None = None
    ) -> LlmOption:
        """Run on the model called ``name`` from the next model request on.

        Without ``reasoning_effort`` the model reasons at its configured effort.
        Raises ``KeyError`` for an unlisted name, ``ValueError`` for an effort
        the model does not list and ``ConfigError`` when the model cannot be
        built; the selection stays unchanged in each case.
        """
        option = self._option(name)
        if reasoning_effort is None:
            reasoning_effort = option.reasoning_effort
        elif reasoning_effort not in option.reasoning_efforts:
            raise ValueError(_effort_choices(option))
        self._current = self.model_for(name)
        self._selected = option
        self._reasoning_effort = reasoning_effort
        return option

    def reaches_compaction(self, state: ContextState) -> bool:
        """Whether the request ``state`` measures should compact first.

        Like Harnessed's ratio trigger, this counts the reserved output too.
        """
        return state.input_tokens + state.reserve_tokens >= self._selected.compact_at

    @property
    def info(self) -> ModelInfo:
        return self._current.info

    @property
    def settings(self) -> GenerationSettings:
        provider_options: dict[str, str] = {}
        if self._reasoning_effort is not None:
            provider_options[REASONING_EFFORT_SETTING] = self._reasoning_effort
        service_tier = self._selected.service_tier or self._service_tier
        if service_tier is not None and takes_service_tier(self._selected.model):
            provider_options[SERVICE_TIER_SETTING] = service_tier
        defaults = self._current.settings
        if not provider_options:
            return defaults
        chosen = GenerationSettings(provider_options=provider_options)
        return defaults.override(chosen)

    async def request(self, request: ModelRequest) -> ModelResponse:
        prepared = self._prepare(request)
        return await self._current.request(prepared)

    def stream(self, request: ModelRequest) -> AbstractAsyncContextManager[ModelStream]:
        prepared = self._prepare(request)
        return self._current.stream(prepared)

    def model_for(self, name: str) -> Model:
        """Resolve a listed model without changing the conversation's selection."""
        model = self._models.get(name)
        if model is None:
            option = self._option(name)
            model = self._model_factory(option)
            self._models[name] = model
        return model

    def _prepare(self, request: ModelRequest) -> ModelRequest:
        # Requests that bypass the agent loop, such as compaction summaries,
        # get the reasoning effort here; the request's own settings win.
        settings = self.settings.override(request.settings)
        messages = tuple(
            _without_foreign_state(message, self._current.info)
            for message in request.messages
        )
        return replace(request, settings=settings, messages=messages)

    def _option(self, name: str) -> LlmOption:
        option = self._options.get(name)
        if option is None:
            raise KeyError(name)
        return option


def _effort_choices(option: LlmOption) -> str:
    if not option.reasoning_efforts:
        return f"{option.name} has no reasoning efforts to choose from"
    choices = ", ".join(option.reasoning_efforts)
    return f"{option.name} reasons at {choices}"


def _without_foreign_state(message: Message, info: ModelInfo) -> Message:
    if not isinstance(message, AssistantMessage) or message.provider_state is None:
        return message
    state = message.provider_state
    if state.provider == info.provider and state.model == info.name:
        return message
    return replace(message, provider_state=None)

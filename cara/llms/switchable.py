import logging
from collections.abc import AsyncGenerator, Callable, Iterable, Mapping
from contextlib import AbstractAsyncContextManager, AsyncExitStack, asynccontextmanager
from dataclasses import replace
from types import TracebackType
from typing import Self

from harnessed.context import ContextState
from harnessed.errors import ConfigError, ProviderError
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
from pydantic_ai.exceptions import ModelAPIError, ModelQuotaExceededError
from pydantic_ai.models.openai_codex import OpenAICodexModel
from pydantic_ai.providers.openai_codex import OpenAICodexProvider

from .codex import CodexCliCredentials, codex_auth_path
from .reasoning import REASONING_EFFORT_SETTING, ReasoningEffort
from .service_tier import SERVICE_TIER_SETTING, ServiceTier, takes_service_tier
from .settings import LlmOption

logger = logging.getLogger(__name__)

_CODEX_PROVIDER = "openai-codex"
_OPENAI_PROVIDER = "openai"


def _create_model(option: LlmOption) -> Model:
    provider, _, model_name = option.model.partition(":")
    if provider != _CODEX_PROVIDER:
        settings = _OVER_WEBSOCKET if provider == _OPENAI_PROVIDER else None
        return PydanticAIModel(
            option.model, settings=settings, context_window=option.max_context_window
        )
    auth_path = codex_auth_path()
    if not auth_path.is_file():
        raise ConfigError(f"No Codex login at {auth_path}. Run `codex login` first.")
    credentials = CodexCliCredentials(auth_path)
    codex_provider = OpenAICodexProvider(credential_source=credentials)
    codex_model = OpenAICodexModel(model_name, provider=codex_provider)
    return PydanticAIModel(codex_model, context_window=option.max_context_window)


_OVER_WEBSOCKET = GenerationSettings(provider_options={"openai_transport": "websocket"})


class SwitchableModel:
    def __init__(
        self,
        options: Iterable[LlmOption],
        default: str,
        *,
        model_factory: Callable[[LlmOption], Model] = _create_model,
        service_tier: ServiceTier | None = None,
        quota_fallbacks: Mapping[str, str] = {},
    ) -> None:
        self._options = {option.name: option for option in options}
        self._quota_fallbacks = dict(quota_fallbacks)
        self._service_tier = service_tier
        self._model_factory = model_factory
        self._models: dict[str, Model] = {}
        self._selected = self._option(default)
        self._current = self._model_for(default)
        self._reasoning_effort: ReasoningEffort | None = self._selected.reasoning_effort
        self._open_sessions = 0
        self._connected: set[str] = set()
        self._connections = AsyncExitStack()

    async def __aenter__(self) -> Self:
        self._open_sessions += 1
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self._open_sessions -= 1
        if self._open_sessions:
            return
        connections = self._connections.pop_all()
        self._connected.clear()
        await connections.aclose()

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
        option = self._option(name)
        if reasoning_effort is None:
            reasoning_effort = option.reasoning_effort
        elif reasoning_effort not in option.reasoning_efforts:
            raise ValueError(_effort_choices(option))
        self._current = self._model_for(name)
        self._selected = option
        self._reasoning_effort = reasoning_effort
        return option

    def reaches_compaction(self, state: ContextState) -> bool:
        return state.input_tokens + state.reserve_tokens >= self._selected.compact_at

    @property
    def info(self) -> ModelInfo:
        return self._current.info

    @property
    def settings(self) -> GenerationSettings:
        return self._settings_for(self._selected, self._current, self._reasoning_effort)

    async def request(self, request: ModelRequest) -> ModelResponse:
        option, model = self._selected, self._current
        prepared = _prepare(request, model.info, self.settings)
        await self._keep_connected(option.name, model)
        try:
            return await model.request(prepared)
        except ProviderError as error:
            model, prepared = await self._fallback(option, request, error)
            return await model.request(prepared)

    @asynccontextmanager
    async def stream(self, request: ModelRequest) -> AsyncGenerator[ModelStream]:
        option, model = self._selected, self._current
        prepared = _prepare(request, model.info, self.settings)
        await self._keep_connected(option.name, model)
        async with AsyncExitStack() as stack:
            try:
                stream = await stack.enter_async_context(model.stream(prepared))
            except ProviderError as error:
                model, prepared = await self._fallback(option, request, error)
                stream = await stack.enter_async_context(model.stream(prepared))
            yield stream

    async def _fallback(
        self, source: LlmOption, request: ModelRequest, error: ProviderError
    ) -> tuple[Model, ModelRequest]:
        target = self._quota_fallbacks.get(source.name)
        if target is None or not _quota_exhausted(error):
            raise error
        logger.warning(
            "Codex quota exhausted for %s. Retrying with %s via the paid OpenAI API.",
            source.name,
            target,
        )
        option = self._option(target)
        model = self._model_for(target)
        settings = self._settings_for(option, model, option.reasoning_effort)
        overrides = dict(request.settings.provider_options)
        overrides.pop(REASONING_EFFORT_SETTING, None)
        request = replace(
            request, settings=replace(request.settings, provider_options=overrides)
        )
        await self._keep_connected(target, model)
        return model, _prepare(request, model.info, settings)

    def _settings_for(
        self, option: LlmOption, model: Model, effort: ReasoningEffort | None
    ) -> GenerationSettings:
        provider_options: dict[str, str] = {}
        if effort is not None:
            provider_options[REASONING_EFFORT_SETTING] = effort
        service_tier = option.service_tier or self._service_tier
        if service_tier is not None and takes_service_tier(option.model):
            provider_options[SERVICE_TIER_SETTING] = service_tier
        defaults = model.settings
        if not provider_options:
            return defaults
        chosen = GenerationSettings(provider_options=provider_options)
        return defaults.override(chosen)

    def _model_for(self, name: str) -> Model:
        model = self._models.get(name)
        if model is None:
            option = self._option(name)
            model = self._model_factory(option)
            self._models[name] = model
        return model

    async def _keep_connected(self, name: str, model: Model) -> None:
        if not self._open_sessions or name in self._connected:
            return
        if isinstance(model, AbstractAsyncContextManager):
            await self._connections.enter_async_context(model)
            self._connected.add(name)

    def _option(self, name: str) -> LlmOption:
        option = self._options.get(name)
        if option is None:
            raise KeyError(name)
        return option


def _quota_exhausted(error: ProviderError) -> bool:
    cause = error.__cause__
    if isinstance(cause, ModelQuotaExceededError):
        return True
    return isinstance(cause, ModelAPIError) and "usage_limit_reached" in (
        cause.provider_error_code,
        cause.provider_error_type,
    )


def _prepare(
    request: ModelRequest, info: ModelInfo, defaults: GenerationSettings
) -> ModelRequest:
    messages = tuple(
        _without_foreign_state(message, info) for message in request.messages
    )
    return replace(
        request, settings=defaults.override(request.settings), messages=messages
    )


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

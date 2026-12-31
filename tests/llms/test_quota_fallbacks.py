import httpx2
import pytest
from harnessed.errors import RateLimited
from harnessed.models import (
    GenerationSettings,
    ModelChunk,
    ModelInfo,
    ModelRequest,
    user,
)
from harnessed.models.pydantic_ai import PydanticAIModel
from harnessed.testing import ScriptedModel
from pydantic import ValidationError
from pydantic_ai.exceptions import ModelQuotaExceededError
from pydantic_ai.models.openai_codex import OpenAICodexModel
from pydantic_ai.providers.openai_codex import (
    OpenAICodexCredentials,
    OpenAICodexProvider,
)

from cara.llms import LlmSettings, SwitchableModel

_CODEX = "codex-gpt-6-luna"
_API = "gpt-6-luna"


@pytest.mark.parametrize(
    "fallbacks",
    [
        pytest.param({"unknown": _API}, id="unknown-source"),
        pytest.param({_CODEX: "unknown"}, id="unknown-target"),
        pytest.param({_API: _API}, id="api-source"),
        pytest.param({_CODEX: _CODEX}, id="codex-target"),
    ],
)
def test_fallbacks_require_listed_codex_and_api_models(fallbacks):
    with pytest.raises(ValidationError, match="quota_fallbacks"):
        LlmSettings(quota_fallbacks=fallbacks)


async def test_exhausted_codex_retries_requests_and_streams_without_changing_selection():
    attempts = []

    def reject(request: httpx2.Request) -> httpx2.Response:
        attempts.append(request)
        return _limit("usage_limit_reached")

    api = ScriptedModel(
        ["first", "second"],
        info=ModelInfo(_API, provider="openai"),
        settings=GenerationSettings(provider_options={"openai_transport": "websocket"}),
    )
    async with httpx2.AsyncClient(
        transport=httpx2.MockTransport(reject)
    ) as http_client:
        model = _model(http_client, api, enabled=True)
        model.select(_CODEX, "high")
        request = ModelRequest((user("Hi"),), settings=model.settings)
        async with model:
            response = await model.request(request)
            assert response.message.text == "first"
            async with model.stream(request) as stream:
                assert "".join([chunk.text async for chunk in stream]) == "second"

    assert len(attempts) == len(api.requests) == 2
    assert model.selected.name == _CODEX
    assert model.reasoning_effort == "high"
    for sent in api.requests:
        assert sent.messages == request.messages
        assert sent.settings.provider_options == {
            "openai_service_tier": "flex",
            "openai_transport": "websocket",
            "openai_reasoning_effort": "low",
        }


@pytest.mark.parametrize(
    ("enabled", "error_type"),
    [(False, "usage_limit_reached"), (True, "rate_limit_exceeded")],
)
async def test_paid_retry_requires_both_opt_in_and_exhausted_quota(enabled, error_type):
    api = ScriptedModel([])
    transport = httpx2.MockTransport(lambda request: _limit(error_type))
    async with httpx2.AsyncClient(transport=transport) as http_client:
        model = _model(http_client, api, enabled=enabled)
        with pytest.raises(RateLimited):
            await model.request(ModelRequest((user("Hi"),)))
    assert not api.requests


async def test_quota_error_after_partial_output_never_replays_the_stream():
    def interrupted():
        yield ModelChunk(text="Partial")
        raise RateLimited("Stopped") from ModelQuotaExceededError(_API, "Quota spent")

    codex = ScriptedModel([interrupted()])
    api = ScriptedModel([])
    model = SwitchableModel(
        LlmSettings().models,
        _CODEX,
        quota_fallbacks={_CODEX: _API},
        model_factory=lambda option: codex if option.name == _CODEX else api,
    )

    async def consume():
        async with model.stream(ModelRequest((user("Hi"),))) as stream:
            assert (await anext(stream)).text == "Partial"
            await anext(stream)

    with pytest.raises(RateLimited, match="Stopped"):
        await consume()
    assert not api.requests


def _limit(error_type: str) -> httpx2.Response:
    return httpx2.Response(
        429,
        json={"error": {"type": error_type, "message": "Limit reached"}},
        headers={"x-should-retry": "false"},
    )


def _model(
    http_client: httpx2.AsyncClient, api: ScriptedModel, *, enabled: bool
) -> SwitchableModel:
    credentials = OpenAICodexCredentials(
        access_token="test-access", refresh_token="test-refresh", account_id="test"
    )
    provider = OpenAICodexProvider(credentials, http_client=http_client)
    codex = PydanticAIModel(OpenAICodexModel(_API, provider=provider))
    settings = LlmSettings(
        default=_CODEX, quota_fallbacks={_CODEX: _API} if enabled else {}
    )
    return SwitchableModel(
        settings.models,
        settings.default,
        model_factory=lambda option: codex if option.name == _CODEX else api,
        quota_fallbacks=settings.quota_fallbacks,
        service_tier="flex",
    )

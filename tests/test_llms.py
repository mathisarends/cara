import asyncio
import json
from types import TracebackType
from typing import Self

import pytest
from harnessed import Agent
from harnessed.context import ContextState
from harnessed.errors import ConfigError
from harnessed.models import (
    AssistantMessage,
    ModelInfo,
    ModelRequest,
    ProviderState,
    user,
)
from harnessed.testing import ScriptedModel
from pydantic import ValidationError
from pydantic_ai.providers.openai_codex import OpenAICodexCredentials

from cara.llms import (
    CodexCliCredentials,
    LlmOption,
    LlmSettings,
    ServiceTier,
    SwitchableModel,
)
from cara.settings import CaraSettings, load_settings

_SOL = LlmOption(
    name="sol",
    model="openai:gpt-6.2-sol",
    max_context_window=1_050_000,
    compact_at=200_000,
)
_LUNA = LlmOption(
    name="codex-luna",
    model="openai-codex:gpt-6-luna",
    max_context_window=272_000,
    compact_at=150_000,
)


def test_llms_load_from_yaml_and_require_a_listed_unique_default(tmp_path):
    path = tmp_path / "cara.yml"
    path.write_text(
        "llms:\n"
        "  default: codex-luna\n"
        "  models:\n"
        "    - {name: sol, model: openai:gpt-6.2-sol, max_context_window: 1050000, compact_at: 200000}\n"
        "    - {name: codex-luna, model: openai-codex:gpt-6-luna, max_context_window: 272000, compact_at: 150000}\n"
        "acknowledgements:\n"
        "  model: codex-luna\n",
        encoding="utf-8",
    )

    settings = load_settings(path).llms

    assert settings.default == "codex-luna"
    assert settings.models == (_SOL, _LUNA)
    with pytest.raises(ValidationError, match="not a listed model"):
        LlmSettings(default="terra", models=(_SOL, _LUNA))
    with pytest.raises(ValidationError, match="must be unique: sol"):
        LlmSettings(default="sol", models=(_SOL, _SOL))
    with pytest.raises(ValidationError, match="exceeds max_context_window"):
        LlmOption(name="m", model="openai:m", max_context_window=10, compact_at=11)


@pytest.mark.parametrize(
    ("model", "reasoning", "error"),
    [
        (
            "openai:gpt-6.2-sol",
            {"reasoning_efforts": ["none", "low"], "reasoning_effort": "low"},
            "does not accept reasoning effort none",
        ),
        (
            "openai:gpt-6-luna",
            {"reasoning_efforts": ["minimal"], "reasoning_effort": "minimal"},
            "does not accept reasoning effort minimal",
        ),
        (
            "openai:gpt-4.1-mini",
            {"reasoning_efforts": ["low"], "reasoning_effort": "low"},
            "does not reason",
        ),
        (
            "anthropic:claude-opus-5-5",
            {"reasoning_efforts": ["low"], "reasoning_effort": "low"},
            "work only with openai:, openai-codex: models",
        ),
        (
            "openai:gpt-6-luna",
            {"reasoning_efforts": ["low", "high"], "reasoning_effort": "max"},
            "set reasoning_effort to one of low, high",
        ),
        (
            "openai:gpt-6-luna",
            {"reasoning_effort": "low"},
            "list reasoning_effort under reasoning_efforts",
        ),
        (
            "openai:gpt-6-luna",
            {"reasoning_efforts": ["low", "low"], "reasoning_effort": "low"},
            "must be unique: low",
        ),
        (
            "openai:gpt-6-luna",
            {"reasoning_efforts": ["ultra"], "reasoning_effort": "ultra"},
            "Input should be 'none', 'minimal'",
        ),
    ],
)
def test_invalid_reasoning_efforts_stop_cara_at_startup(model, reasoning, error):
    with pytest.raises(ValidationError, match=error):
        LlmOption(
            name="m",
            model=model,
            max_context_window=272_000,
            compact_at=200_000,
            **reasoning,
        )


def test_quick_decisions_need_a_listed_model_that_can_skip_reasoning():
    reasoning_sol = LlmOption(
        name="sol",
        model="openai:gpt-6.2-sol",
        max_context_window=1_050_000,
        compact_at=200_000,
        reasoning_efforts=("low", "high"),
        reasoning_effort="low",
    )
    models = {"default": "sol", "models": [reasoning_sol.model_dump()]}

    steering_only = CaraSettings.model_validate(
        {"llms": models, "acknowledgements": None}
    )

    assert steering_only.acknowledgements is None
    with pytest.raises(ValidationError, match="set it to one of sol"):
        CaraSettings.model_validate({"llms": models})
    with pytest.raises(ValidationError, match="must allow the reasoning effort none"):
        CaraSettings.model_validate(
            {"llms": models, "acknowledgements": {"model": "sol"}}
        )


def test_a_switch_changes_the_model_its_context_window_and_compaction():
    built: list[str] = []

    def factory(option: LlmOption) -> ScriptedModel:
        built.append(option.name)
        info = ModelInfo(option.model, context_window=option.max_context_window)
        return ScriptedModel([], info=info)

    switchable_model = SwitchableModel((_SOL, _LUNA), "sol", model_factory=factory)
    assert built == ["sol"]
    assert switchable_model.info.context_window == 1_050_000
    assert not switchable_model.reaches_compaction(_state_at(150_000))

    switchable_model.select("codex-luna")

    assert switchable_model.selected == _LUNA
    assert switchable_model.info.context_window == 272_000
    assert switchable_model.reaches_compaction(_state_at(150_000))
    assert built == ["sol", "codex-luna"]


def test_a_failed_switch_keeps_the_current_model():
    def factory(option: LlmOption) -> ScriptedModel:
        if option is _LUNA:
            raise ConfigError("No Codex login")
        return ScriptedModel([])

    switchable_model = SwitchableModel((_SOL, _LUNA), "sol", model_factory=factory)

    with pytest.raises(KeyError):
        switchable_model.select("terra")
    with pytest.raises(ConfigError):
        switchable_model.select("codex-luna")
    assert switchable_model.selected == _SOL


def test_a_request_drops_the_signed_state_of_another_models_answers():
    models = {
        option.name: ScriptedModel(
            ["fertig"], info=ModelInfo(option.name, provider="openai")
        )
        for option in (_SOL, _LUNA)
    }
    switchable_model = SwitchableModel(
        (_SOL, _LUNA), "sol", model_factory=lambda option: models[option.name]
    )
    own_answer = AssistantMessage("Hallo", provider_state=_state("codex-luna"))
    other_answer = AssistantMessage("Gewechselt", provider_state=_state("sol"))
    request = ModelRequest((user("Hi"), own_answer, other_answer, user("Und?")))
    switchable_model.select("codex-luna")

    asyncio.run(switchable_model.request(request))

    (sent,) = models["codex-luna"].requests
    assert sent.messages[1] == own_answer
    assert sent.messages[2].provider_state is None
    assert sent.messages[2].text == "Gewechselt"


def test_each_request_carries_the_selected_reasoning_effort():
    luna = LlmOption(
        name="luna",
        model="openai-codex:gpt-6-luna",
        max_context_window=272_000,
        compact_at=200_000,
        reasoning_efforts=("low", "medium", "high"),
        reasoning_effort="low",
    )
    scripted_model = ScriptedModel(["a", "b", "c"])
    switchable_model = SwitchableModel(
        (luna, _SOL), "luna", model_factory=lambda option: scripted_model
    )
    request = ModelRequest((user("Hi"),))

    asyncio.run(switchable_model.request(request))
    switchable_model.select("luna", "high")
    asyncio.run(switchable_model.request(request))
    with pytest.raises(ValueError, match="luna reasons at low, medium, high"):
        switchable_model.select("luna", "max")
    asyncio.run(switchable_model.request(request))

    efforts = [
        sent.settings.provider_options.get("openai_reasoning_effort")
        for sent in scripted_model.requests
    ]
    assert efforts == ["low", "high", "high"]
    switchable_model.select("sol")
    assert switchable_model.reasoning_effort is None
    switchable_model.select("luna")
    assert switchable_model.reasoning_effort == "low"


def test_each_openai_request_carries_the_service_tier_of_the_selected_model():
    terra = LlmOption(
        name="terra",
        model="openai:gpt-6.1-terra",
        max_context_window=1_050_000,
        compact_at=200_000,
        service_tier="flex",
    )
    options = (_SOL, terra, _LUNA)

    assert _requested_tiers(options, "fast") == {
        "sol": "fast",
        "terra": "flex",
        "codex-luna": None,
    }
    assert _requested_tiers(options, None) == {
        "sol": None,
        "terra": "flex",
        "codex-luna": None,
    }


def _requested_tiers(
    options: tuple[LlmOption, ...], service_tier: ServiceTier | None
) -> dict[str, str | None]:
    scripted_model = ScriptedModel(["a"] * len(options))
    switchable_model = SwitchableModel(
        options,
        options[0].name,
        model_factory=lambda option: scripted_model,
        service_tier=service_tier,
    )
    request = ModelRequest((user("Hi"),))
    for option in options:
        switchable_model.select(option.name)
        asyncio.run(switchable_model.request(request))
    return {
        option.name: sent.settings.provider_options.get("openai_service_tier")
        for option, sent in zip(options, scripted_model.requests, strict=True)
    }


def test_a_service_tier_needs_a_model_on_the_openai_api():
    codex_luna = _LUNA.model_dump()

    with pytest.raises(ValidationError, match="only openai: models do"):
        LlmOption.model_validate(codex_luna | {"service_tier": "fast"})
    with pytest.raises(ValidationError, match="acknowledgements model 'codex-luna'"):
        CaraSettings.model_validate(
            {
                "llms": {"default": "codex-luna", "models": [codex_luna]},
                "acknowledgements": {"model": "codex-luna", "service_tier": "fast"},
            }
        )


def test_models_stay_connected_until_the_last_session_ends():
    models = {
        "sol": _ConnectedModel(["a", "b"]),
        "codex-luna": _ConnectedModel(["c", "d"]),
    }
    switchable_model = SwitchableModel(
        (_SOL, _LUNA), "sol", model_factory=lambda option: models[option.name]
    )
    agent = Agent(model=switchable_model)

    async def scenario() -> None:
        async with agent.session() as conversation:
            await conversation.run("Hi")
            async with agent.session() as background:
                await background.run("Check")
            switchable_model.select("codex-luna")
            await conversation.run("Und jetzt?")
            await conversation.run("Danke")
            assert [model.connections for model in models.values()] == [1, 1]
            assert [model.disconnections for model in models.values()] == [0, 0]

    asyncio.run(scenario())

    assert [model.connections for model in models.values()] == [1, 1]
    assert [model.disconnections for model in models.values()] == [1, 1]


class _ConnectedModel(ScriptedModel):
    connections = 0
    disconnections = 0

    async def __aenter__(self) -> Self:
        self.connections += 1
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.disconnections += 1


def _state(model: str) -> ProviderState:
    return ProviderState(
        format="pydantic-ai.response",
        version=1,
        provider="openai",
        model=model,
        data={},
    )


def test_refreshed_codex_tokens_are_written_back_for_the_codex_cli(tmp_path):
    auth_path = tmp_path / "auth.json"
    auth = {
        "OPENAI_API_KEY": None,
        "tokens": {
            "id_token": "id",
            "access_token": "old-access",
            "refresh_token": "old-refresh",
            "account_id": "account",
        },
        "last_refresh": "2026-11-01T00:00:00Z",
    }
    auth_path.write_text(json.dumps(auth), encoding="utf-8")
    credential_source = CodexCliCredentials(auth_path)
    refreshed = OpenAICodexCredentials(
        access_token="new-access", refresh_token="new-refresh", account_id="account"
    )

    asyncio.run(credential_source.save(refreshed))

    stored = json.loads(auth_path.read_text(encoding="utf-8"))
    assert stored["OPENAI_API_KEY"] is None
    assert stored["tokens"] == {
        "id_token": "id",
        "access_token": "new-access",
        "refresh_token": "new-refresh",
        "account_id": "account",
    }
    assert stored["last_refresh"] != auth["last_refresh"]
    assert asyncio.run(credential_source.load()) == refreshed


def _state_at(tokens: int) -> ContextState:
    return ContextState(
        input_tokens=tokens - 1_000,
        reserve_tokens=1_000,
        context_window=None,
        turns_since_compaction=1,
    )

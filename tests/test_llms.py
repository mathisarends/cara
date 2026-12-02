import asyncio
import json

import pytest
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

from cara.llms import CodexCliCredentials, LlmOption, LlmSettings, SwitchableModel
from cara.settings import load_settings

_SOL = LlmOption(name="sol", model="openai:gpt-6.2-sol", context_window=1_050_000)
_LUNA = LlmOption(
    name="codex-luna", model="openai-codex:gpt-6-luna", context_window=272_000
)


def test_llms_load_from_yaml_and_require_a_listed_unique_default(tmp_path):
    path = tmp_path / "cara.yml"
    path.write_text(
        "llms:\n"
        "  default: codex-luna\n"
        "  models:\n"
        "    - {name: sol, model: openai:gpt-6.2-sol, context_window: 1050000}\n"
        "    - {name: codex-luna, model: openai-codex:gpt-6-luna, context_window: 272000}\n",
        encoding="utf-8",
    )

    settings = load_settings(path).llms

    assert settings.default == "codex-luna"
    assert settings.models == (_SOL, _LUNA)
    with pytest.raises(ValidationError, match="not a listed model"):
        LlmSettings(default="terra", models=(_SOL, _LUNA))
    with pytest.raises(ValidationError, match="must be unique: sol"):
        LlmSettings(default="sol", models=(_SOL, _SOL))


def test_a_switch_changes_the_model_and_its_context_window():
    built: list[str] = []

    def factory(option: LlmOption) -> ScriptedModel:
        built.append(option.name)
        info = ModelInfo(option.model, context_window=option.context_window)
        return ScriptedModel([], info=info)

    switchable_model = SwitchableModel((_SOL, _LUNA), "sol", model_factory=factory)
    assert built == ["sol"]
    assert switchable_model.info.context_window == 1_050_000

    switchable_model.select("codex-luna")

    assert switchable_model.selected == _LUNA
    assert switchable_model.info.context_window == 272_000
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
    assert sent.messages[2].content == "Gewechselt"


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

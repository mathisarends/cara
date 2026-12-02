import asyncio

import pytest
from doubles import ScriptedPrompts
from harnessed.kernel import Scope
from harnessed.models import SystemMessage
from harnessed.testing import ScriptedModel
from pydantic import ValidationError

from cara.agent import CaraAgent
from cara.extensions.acknowledgements import SpokenAcknowledgements
from cara.extensions.language import Language
from cara.settings import load_settings
from cara.voice.acknowledgement import ACKNOWLEDGE


@pytest.mark.parametrize(
    ("yaml", "instruction"),
    [
        ("language: de", "ISO 639-1 code 'de'"),
        ("language: en", "ISO 639-1 code 'en'"),
        ("{}", "Reply in the user's language"),
    ],
)
def test_reply_language_reaches_both_model_requests(tmp_path, yaml, instruction):
    path = tmp_path / "cara.yml"
    path.write_text(yaml, encoding="utf-8")
    language = load_settings(path).language
    question = "Will it rain tomorrow?"
    conversation_model = ScriptedModel(["A reply"])
    feedback_model = ScriptedModel(["An acknowledgement"])
    prompts = ScriptedPrompts(question)
    language_plugin = Language(language)
    agent = CaraAgent(
        conversation_model, plugins=[language_plugin], runtime_plugins=[prompts]
    )
    acknowledgements = SpokenAcknowledgements(feedback_model, language=language)

    async def run():
        await agent.run()
        async with Scope() as scope:
            await scope.install([acknowledgements], strict=True)
            await scope.get(ACKNOWLEDGE)(question)

    asyncio.run(run())
    for model in (conversation_model, feedback_model):
        (request,) = model.requests
        assert any(
            isinstance(message, SystemMessage) and instruction in message.text
            for message in request.messages
        )


def test_language_setting_rejects_a_spelled_out_name(tmp_path):
    path = tmp_path / "cara.yml"
    path.write_text("language: German", encoding="utf-8")
    with pytest.raises(ValidationError, match="language"):
        load_settings(path)

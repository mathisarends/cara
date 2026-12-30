import pytest
from doubles import ScriptedPrompts, cara_host
from harnessed.models import SystemMessage
from harnessed.testing import ScriptedModel
from pydantic import ValidationError

from cara import run_channels
from cara.settings import load_settings
from cara.voice.wording import Language


@pytest.mark.parametrize(
    ("yaml", "instruction"),
    [
        ("language: de", "ISO 639-1 code 'de'"),
        ("language: en", "ISO 639-1 code 'en'"),
        ("{}", "Reply in the user's language"),
    ],
)
async def test_reply_language_reaches_the_model(tmp_path, yaml, instruction):
    path = tmp_path / "cara.yml"
    path.write_text(yaml, encoding="utf-8")
    language = load_settings(path).language
    model = ScriptedModel(["A reply"])
    prompts = ScriptedPrompts("Will it rain tomorrow?")
    language_plugin = Language(language)
    host = cara_host(model, plugins=[language_plugin], host_plugins=[prompts])

    await run_channels(host)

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

import asyncio
from pathlib import Path

from harnessed import Agent
from harnessed.models import ToolMessage
from harnessed.plugins import Filesystem, LocalWorkspace
from harnessed.testing import ScriptedModel, call, reply

from cara.extensions.wake_word import (
    SwitchableWakeWord,
    WakeWord,
    WakeWordSettings,
    WakeWordSwitching,
)
from cara.settings import CaraSettings
from cara.settings_file import SettingsFile, SettingsGuard

_CONTENT = "wake_word:\n  # The phrase that wakes Cara.\n  wake_word: hey_mycroft\n"


def _run(
    tmp_path: Path, switchable_wake_word: SwitchableWakeWord, steps: list
) -> list[ToolMessage]:
    async def apply(settings: CaraSettings) -> None:
        await switchable_wake_word.apply(settings.wake_word)

    settings_file = SettingsFile(tmp_path / "cara.yml", listeners=[apply])
    model = ScriptedModel([*steps, reply("Done.")])
    plugins = [
        LocalWorkspace(root=tmp_path),
        Filesystem(),
        SettingsGuard(settings_file, tmp_path),
        WakeWordSwitching(switchable_wake_word, settings_file),
    ]
    agent = Agent(model=model, plugins=plugins)

    async def scenario() -> None:
        async with agent.session() as session:
            await session.run("Change your wake word.")

    asyncio.run(scenario())
    return [m for m in model.requests[-1].messages if isinstance(m, ToolMessage)]


def test_an_invalid_edit_of_cara_yml_is_undone_and_explained(tmp_path: Path) -> None:
    settings_path = tmp_path / "cara.yml"
    settings_path.write_text(_CONTENT, encoding="utf-8")
    switchable_wake_word = SwitchableWakeWord(
        WakeWordSettings(wake_word=WakeWord.HEY_MYCROFT)
    )

    (result,) = _run(
        tmp_path,
        switchable_wake_word,
        [call("edit", path="cara.yml", old="hey_mycroft", new="hey_siri")],
    )

    assert result.is_error
    assert "hey_friday" in result.text
    assert settings_path.read_text(encoding="utf-8") == _CONTENT
    assert switchable_wake_word.settings.wake_word is WakeWord.HEY_MYCROFT


def test_a_valid_edit_of_cara_yml_switches_the_wake_word(tmp_path: Path) -> None:
    settings_path = tmp_path / "cara.yml"
    settings_path.write_text(_CONTENT, encoding="utf-8")
    switchable_wake_word = SwitchableWakeWord(WakeWordSettings())

    (result,) = _run(
        tmp_path,
        switchable_wake_word,
        [call("edit", path="cara.yml", old="hey_mycroft", new="alfred")],
    )

    assert not result.is_error
    assert switchable_wake_word.settings.wake_word is WakeWord.ALFRED


def test_switch_wake_word_applies_and_saves_the_choice(tmp_path: Path) -> None:
    settings_path = tmp_path / "cara.yml"
    settings_path.write_text(_CONTENT, encoding="utf-8")
    switchable_wake_word = SwitchableWakeWord(WakeWordSettings())

    (result,) = _run(
        tmp_path,
        switchable_wake_word,
        [call("switch_wake_word", wake_word="hey_friday")],
    )

    assert not result.is_error
    assert switchable_wake_word.settings.wake_word is WakeWord.HEY_FRIDAY
    expected = _CONTENT.replace("hey_mycroft", "hey_friday")
    assert settings_path.read_text(encoding="utf-8") == expected

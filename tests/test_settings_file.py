import asyncio
import os
from pathlib import Path

import pytest

from cara.extensions.wake_word import WakeWord
from cara.settings import CaraSettings
from cara.settings_file import SettingsError, SettingsFile

_CONTENT = """\
# Cara's settings.
language: de
codex:
  # null uses the default model.
  model: null
audio:
  inputs: {local: null}
  default: pc
  outputs:
    - type: local
      name: pc
wake_word:
  # The phrase that wakes Cara.
  wake_word: hey_mycroft
  sensitivity: 0.5
"""


class _AppliedSettings:
    def __init__(self, *, fails: bool = False) -> None:
        self.applied: list[CaraSettings] = []
        self._fails = fails

    async def __call__(self, settings: CaraSettings) -> None:
        if self._fails:
            raise RuntimeError("model does not load")
        self.applied.append(settings)


def test_set_value_keeps_comments_and_applies_the_change(tmp_path: Path) -> None:
    path = tmp_path / "cara.yml"
    path.write_text(_CONTENT, encoding="utf-8")
    applied = _AppliedSettings()
    settings_file = SettingsFile(path, listeners=[applied])

    asyncio.run(settings_file.set_value("wake_word", "wake_word", "hey_friday"))

    expected = _CONTENT.replace("wake_word: hey_mycroft", "wake_word: hey_friday")
    assert path.read_text(encoding="utf-8") == expected
    assert [item.wake_word.wake_word for item in applied.applied] == [
        WakeWord.HEY_FRIDAY
    ]


def test_set_value_adds_a_missing_section(tmp_path: Path) -> None:
    path = tmp_path / "cara.yml"
    settings_file = SettingsFile(path, listeners=[])

    asyncio.run(settings_file.set_value("wake_word", "wake_word", "alfred"))

    assert path.read_text(encoding="utf-8") == "wake_word:\n  wake_word: alfred\n"


def test_set_value_rejects_an_unknown_wake_word(tmp_path: Path) -> None:
    path = tmp_path / "cara.yml"
    path.write_text(_CONTENT, encoding="utf-8")
    applied = _AppliedSettings()
    settings_file = SettingsFile(path, listeners=[applied])

    with pytest.raises(SettingsError, match="wake_word"):
        asyncio.run(settings_file.set_value("wake_word", "wake_word", "hey_siri"))

    assert path.read_text(encoding="utf-8") == _CONTENT
    assert applied.applied == []


def test_an_invalid_edit_is_undone(tmp_path: Path) -> None:
    path = tmp_path / "cara.yml"
    path.write_text(_CONTENT, encoding="utf-8")
    applied = _AppliedSettings()
    settings_file = SettingsFile(path, listeners=[applied])

    async def edit() -> None:
        async with settings_file.edit():
            path.write_text(_CONTENT.replace("0.5", "1.5"), encoding="utf-8")

    with pytest.raises(SettingsError, match="sensitivity"):
        asyncio.run(edit())

    assert path.read_text(encoding="utf-8") == _CONTENT
    assert applied.applied == []


def test_an_edit_that_cannot_be_applied_is_undone(tmp_path: Path) -> None:
    path = tmp_path / "cara.yml"
    path.write_text(_CONTENT, encoding="utf-8")
    settings_file = SettingsFile(path, listeners=[_AppliedSettings(fails=True)])

    async def edit() -> None:
        async with settings_file.edit():
            changed = _CONTENT.replace("hey_mycroft", "ok_jarvis")
            path.write_text(changed, encoding="utf-8")

    with pytest.raises(SettingsError, match="model does not load"):
        asyncio.run(edit())

    assert path.read_text(encoding="utf-8") == _CONTENT


def test_reload_applies_an_outside_change_and_ignores_an_invalid_one(
    tmp_path: Path,
) -> None:
    path = tmp_path / "cara.yml"
    path.write_text(_CONTENT, encoding="utf-8")
    applied = _AppliedSettings()
    settings_file = SettingsFile(path, listeners=[applied])

    async def change(content: str, modified_ns: int) -> None:
        path.write_text(content, encoding="utf-8")
        # Distinct times, since file systems with coarse ones would hide a change.
        os.utime(path, ns=(modified_ns, modified_ns))
        await settings_file.reload()

    asyncio.run(change(_CONTENT.replace("hey_mycroft", "mr_anderson"), 10**18))
    asyncio.run(change(_CONTENT.replace("hey_mycroft", "hey_siri"), 2 * 10**18))

    assert [item.wake_word.wake_word for item in applied.applied] == [
        WakeWord.MR_ANDERSON
    ]

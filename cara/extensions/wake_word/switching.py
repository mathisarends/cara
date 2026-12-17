from typing import Protocol

from harnessed import Plugin, tool
from harnessed.tools import ToolError
from pydantic import BaseModel

from .catalog import WakeWord
from .switchable import SwitchableWakeWord

_INSTRUCTIONS = (
    "The user wakes you with a wake word. list_wake_words shows the ones you "
    "can listen for and marks the current one. switch_wake_word changes it "
    "only when the user asks: it applies from the next thing the user says "
    "and stays in cara.yml across restarts. After a switch, tell the user the "
    "new phrase to say."
)


class SettingsWriter(Protocol):
    """Changes one value of cara.yml and applies it while Cara runs.

    It raises ``ValueError`` and leaves the file as it was when the change
    breaks the settings.
    """

    async def set_value(self, section: str, key: str, value: str) -> None: ...


class WakeWordChoice(BaseModel):
    name: WakeWord
    # What the user says to wake Cara with this wake word.
    phrase: str
    selected: bool


class WakeWordSwitching(Plugin):
    """Let Cara change her wake word while she runs and keep it in cara.yml."""

    def __init__(
        self,
        switchable_wake_word: SwitchableWakeWord,
        settings_writer: SettingsWriter,
    ) -> None:
        super().__init__()
        self._switchable_wake_word = switchable_wake_word
        self._settings_writer = settings_writer

    def instructions(self) -> str:
        return _INSTRUCTIONS

    @tool(
        description="List the wake words you can listen for and mark the current one.",
        readonly=True,
    )
    async def list_wake_words(self) -> list[WakeWordChoice]:
        return [self._choice(wake_word) for wake_word in WakeWord]

    @tool(description="Listen for wake_word from now on and save it in cara.yml.")
    async def switch_wake_word(self, wake_word: WakeWord) -> WakeWordChoice:
        try:
            await self._settings_writer.set_value(
                "wake_word", "wake_word", wake_word.value
            )
        except ValueError as error:
            raise ToolError(f"Cannot switch to {wake_word}: {error}") from error
        return self._choice(wake_word)

    def _choice(self, wake_word: WakeWord) -> WakeWordChoice:
        selected = wake_word == self._switchable_wake_word.settings.wake_word
        return WakeWordChoice(
            name=wake_word, phrase=wake_word.phrase, selected=selected
        )

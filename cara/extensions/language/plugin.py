from harnessed import Plugin, SystemPrompt

from cara.voice.language import reply_language_instruction


class Language(Plugin):
    """Set the language Cara uses when speaking to the user."""

    def __init__(self, language: str | None = None) -> None:
        super().__init__()
        self._language = language

    def instructions(self) -> SystemPrompt:
        instruction = reply_language_instruction(self._language)
        return SystemPrompt(instruction)

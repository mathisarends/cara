from harnessed import Plugin

from cara.voice import reply_language_instruction


class Language(Plugin):
    """Set the language Cara uses when speaking to the user."""

    def __init__(self, language: str | None = None) -> None:
        super().__init__()
        self._language = language

    def instructions(self) -> str:
        return reply_language_instruction(self._language)

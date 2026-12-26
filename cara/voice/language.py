from harnessed import Plugin


def reply_language_instruction(language: str | None) -> str:
    if language is None:
        return "Reply in the user's language."
    return (
        f"Use the language identified by ISO 639-1 code '{language}' for replies "
        "to the user, even when they speak another language."
    )


class Language(Plugin):
    def __init__(self, language: str | None = None) -> None:
        super().__init__()
        self._language = language

    def instructions(self) -> str:
        return reply_language_instruction(self._language)

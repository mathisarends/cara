def reply_language_instruction(language: str | None) -> str:
    if language is None:
        return "Reply in the user's language."
    return (
        f"Use the language identified by ISO 639-1 code '{language}' for replies "
        "to the user, even when they speak another language."
    )

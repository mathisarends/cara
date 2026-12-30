from harnessed.models import UserMessage

_HEARD_EXCERPT_WORDS = 12


def interruption_notice(reply: str, heard: str) -> UserMessage:
    text = reply.strip()
    heard = heard.strip()
    if not text:
        notice = "The user interrupted you before you had said anything aloud."
    elif not heard:
        notice = (
            "The user interrupted you before hearing any of your reply. "
            "Do not assume they know anything from it."
        )
    elif heard == text:
        notice = "The user interrupted you after hearing everything you had said."
    else:
        notice = (
            f"The user interrupted you. They heard your reply only up to "
            f'"{_tail(heard)}". '
            "They did not hear the rest, so do not assume they know it."
        )
    return UserMessage(notice)


def _tail(heard: str) -> str:
    words = heard.split()
    if len(words) <= _HEARD_EXCERPT_WORDS:
        return heard
    excerpt = " ".join(words[-_HEARD_EXCERPT_WORDS:])
    return f"…{excerpt}"

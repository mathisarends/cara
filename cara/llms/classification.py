import re
from dataclasses import dataclass
from enum import StrEnum

from harnessed.models import (
    GenerationSettings,
    Model,
    ModelRequest,
    SystemMessage,
    UserMessage,
)

from .reasoning import REASONING_EFFORT_SETTING

_WITHOUT_REASONING = GenerationSettings(
    provider_options={REASONING_EFFORT_SETTING: "none"}
)
_COMPLETE_WORD = re.compile(r"\W*(\w+)\W")
_FIRST_WORD = re.compile(r"\W*(\w+)")
_MAX_SINGLE_WORD_CHARACTERS = 80


@dataclass(frozen=True, slots=True)
class Classification[L: StrEnum]:
    label: L | None
    written: str


async def classify[L: StrEnum](
    model: Model, instructions: str, text: str, *, labels: type[L]
) -> Classification[L]:
    words = ", ".join(labels)
    system = SystemMessage(f"{instructions} Answer with exactly one word: {words}.")
    user = UserMessage(text)
    request = ModelRequest(messages=(system, user), settings=_WITHOUT_REASONING)
    written = ""
    part_index = None
    async with model.stream(request) as stream:
        async for chunk in stream:
            text = chunk.text
            if not text:
                continue
            index = chunk.text_part.index if chunk.text_part is not None else None
            starts_new_part = part_index is not None and index != part_index
            if starts_new_part and written.strip():
                break
            part_index = index
            written += text
            if (
                _COMPLETE_WORD.match(written)
                or len(written) > _MAX_SINGLE_WORD_CHARACTERS
            ):
                break
    label = _label(written, labels)
    return Classification(label, written)


def _label[L: StrEnum](written: str, labels: type[L]) -> L | None:
    first_word = _FIRST_WORD.match(written)
    if first_word is None:
        return None
    word = first_word.group(1).casefold()
    for label in labels:
        if label == word:
            return label
    return None

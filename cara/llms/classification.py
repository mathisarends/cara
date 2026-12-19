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

# A label is decided in one quick step, without reasoning.
_WITHOUT_REASONING = GenerationSettings(
    provider_options={REASONING_EFFORT_SETTING: "none"}
)
# A word is complete once something other than a letter follows it.
_COMPLETE_WORD = re.compile(r"\W*(\w+)\W")
_FIRST_WORD = re.compile(r"\W*(\w+)")
# More than this and the model is not answering with a single word.
_MAX_SINGLE_WORD_CHARACTERS = 80


@dataclass(frozen=True, slots=True)
class Classification[L: StrEnum]:
    """The label a model gave, None when it gave none of them, and what it wrote."""

    label: L | None
    written: str


async def classify[L: StrEnum](
    model: Model, instructions: str, text: str, labels: type[L]
) -> Classification[L]:
    """Ask ``model`` which of ``labels`` fits ``text``, answering in one word.

    Only the first word counts, and reading stops once it is complete, so a
    model that runs on after it costs no time. The model must accept the
    reasoning effort none.
    """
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
            # Codex writes its answer as a preamble and then again in full.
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

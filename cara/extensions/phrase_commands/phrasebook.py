import logging
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Self

from pydantic import BaseModel, ValidationError

from cara.commands import Command

from .pack import CommandPhrases, FixedPhrase, PhrasePack

logger = logging.getLogger(__name__)

# {volume} in a phrase stands for the argument of that name.
_SLOT = re.compile(r"\{([A-Za-z_]\w*)\}")
# What speech recognition writes around a word, not what the user said.
_EDGE_PUNCTUATION = ".,!?;:…\"'„“”"


@dataclass(frozen=True, slots=True)
class PhraseMatch:
    """The command an utterance means, with its arguments and reply template."""

    command: Command[Any]
    arguments: BaseModel
    reply: str | None


class Phrasebook:
    """The phrases of one language, bound to the commands Cara has.

    An utterance means a command only as a whole: "light off when the timer
    ends" is not "light off". Phrases are tried in the order of the pack.
    """

    def __init__(self, fillers: frozenset[str], phrases: Iterable["_BoundPhrase"]):
        self._fillers = fillers
        self._phrases = tuple(phrases)

    @classmethod
    def bind(cls, pack: PhrasePack, commands: Iterable[Command[Any]]) -> Self:
        """Compile the pack's phrases for ``commands``.

        Phrases of a command Cara does not have are left out, as when its
        integration is not installed. Raises ``ValueError`` for a phrase that
        does not fit its command.
        """
        by_name = {command.name: command for command in commands}
        number_words = _NumberWords(pack.numbers)
        phrases: list[_BoundPhrase] = []
        for name, entry in pack.commands.items():
            command = by_name.get(name)
            if command is None:
                logger.info("No command %s for the phrases of the pack", name)
                continue
            phrases.extend(_bound_phrases(command, entry, number_words))
        fillers = frozenset(filler.lower() for filler in pack.fillers or ())
        return cls(fillers, phrases)

    def match(self, transcript: str) -> PhraseMatch | None:
        utterance = self._normalized(transcript)
        for phrase in self._phrases:
            match = phrase.match(utterance)
            if match is not None:
                return match
        return None

    def _normalized(self, transcript: str) -> str:
        words = (word.strip(_EDGE_PUNCTUATION) for word in transcript.lower().split())
        return " ".join(word for word in words if word and word not in self._fillers)


class _BoundPhrase:
    """One phrase of a command, compiled to tell whether an utterance says it."""

    def __init__(
        self,
        command: Command[Any],
        pattern: re.Pattern[str],
        *,
        fixed_arguments: Mapping[str, object],
        number_words: "_NumberWords",
        reply: str | None,
    ) -> None:
        self._command = command
        self._pattern = pattern
        self._fixed_arguments = fixed_arguments
        self._number_words = number_words
        self._reply = reply

    def match(self, utterance: str) -> PhraseMatch | None:
        found = self._pattern.fullmatch(utterance)
        if found is None:
            return None
        values = dict(self._fixed_arguments)
        for slot, text in found.groupdict().items():
            if text is not None:
                values[slot] = self._number_words.value(text)
        try:
            arguments = self._command.arguments.model_validate(values)
        except ValidationError:
            # Said like the command, but with a value it does not accept,
            # such as a volume of 250. The model can explain that.
            return None
        return PhraseMatch(self._command, arguments, self._reply)


class _NumberWords:
    """Whole numbers as speech recognition writes them: digits or the pack's words."""

    def __init__(self, words: Mapping[str, int]) -> None:
        self._words = {word.lower(): value for word, value in words.items()}
        longest_first = sorted(map(re.escape, self._words), key=len, reverse=True)
        self._expression = "|".join([r"\d+", *longest_first])

    def capture(self, slot: re.Match[str]) -> str:
        """The group that captures one number under the name of ``slot``."""
        return f"(?P<{slot.group(1)}>{self._expression})"

    def value(self, text: str) -> int:
        if text.isdecimal():
            return int(text)
        return self._words[text]


def _bound_phrases(
    command: Command[Any], entry: CommandPhrases, number_words: _NumberWords
) -> list[_BoundPhrase]:
    bound: list[_BoundPhrase] = []
    for phrase in entry.phrases or ():
        match phrase:
            case FixedPhrase(phrase=text, arguments=fixed_arguments):
                pass
            case str() as text:
                fixed_arguments = {}
        slots = _SLOT.findall(text)
        _check_arguments(command, text, slots, fixed_arguments)
        expression = _SLOT.sub(number_words.capture, text)
        try:
            pattern = re.compile(expression, re.IGNORECASE)
        except re.error as error:
            raise ValueError(
                f"The phrase {text!r} of {command.name} is not valid: {error}"
            ) from error
        bound_phrase = _BoundPhrase(
            command,
            pattern,
            fixed_arguments=fixed_arguments,
            number_words=number_words,
            reply=entry.reply,
        )
        bound.append(bound_phrase)
    return bound


def _check_arguments(
    command: Command[Any],
    phrase: str,
    slots: list[str],
    fixed_arguments: Mapping[str, object],
) -> None:
    """Fail for a phrase that could never fill the arguments of its command."""
    fields = command.arguments.model_fields
    given = [*slots, *fixed_arguments]
    unknown = sorted(set(given) - fields.keys())
    if unknown:
        raise ValueError(
            f"The phrase {phrase!r} names arguments that {command.name} does "
            f"not take: {', '.join(unknown)}"
        )
    if len(given) != len(set(given)):
        raise ValueError(
            f"The phrase {phrase!r} of {command.name} gives an argument twice"
        )
    not_numbers = sorted(slot for slot in slots if fields[slot].annotation is not int)
    if not_numbers:
        raise ValueError(
            f"The phrase {phrase!r} of {command.name} can only fill whole "
            f"numbers from speech, not {', '.join(not_numbers)}"
        )
    missing = sorted(
        name
        for name, field in fields.items()
        if field.is_required() and name not in given
    )
    if missing:
        raise ValueError(
            f"The phrase {phrase!r} leaves out arguments that {command.name} "
            f"needs: {', '.join(missing)}"
        )
    if not slots:
        try:
            command.arguments.model_validate(fixed_arguments)
        except ValidationError as error:
            raise ValueError(
                f"The phrase {phrase!r} gives {command.name} arguments it "
                f"does not accept: {error}"
            ) from error

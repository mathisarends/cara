from enum import StrEnum
from pathlib import Path
from typing import Annotated

import yaml
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

_PACKAGED_DIR = Path(__file__).parent / "phrases"

type _Phrase = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
type _Phrases = Annotated[tuple[_Phrase, ...], Field(min_length=1)]


class ClipKind(StrEnum):
    """What a clip answers to."""

    # The user asks Cara to do or change something.
    ACTION = "action"
    # Cara looks up how things are or what the user asked about.
    LOOKUP = "lookup"
    # The user corrects Cara while she works.
    CORRECTION = "correction"


class ClipPhrases(BaseModel):
    """The phrases Cara may say for each kind of request, one picked at a time."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    action: _Phrases
    lookup: _Phrases
    correction: _Phrases

    def of(self, kind: ClipKind) -> tuple[str, ...]:
        match kind:
            case ClipKind.ACTION:
                return self.action
            case ClipKind.LOOKUP:
                return self.lookup
            case ClipKind.CORRECTION:
                return self.correction

    def all(self) -> tuple[str, ...]:
        """Every phrase once, in the order listed."""
        listed = (*self.action, *self.lookup, *self.correction)
        return tuple(dict.fromkeys(listed))


def packaged_languages() -> tuple[str, ...]:
    """The reply languages Cara has stock phrases for, as ISO 639-1 codes."""
    languages = sorted(path.stem for path in _PACKAGED_DIR.glob("*.yml"))
    return tuple(languages)


def packaged_phrases(language: str | None) -> ClipPhrases | None:
    """The phrases that ship with Cara for ``language``; None when there are none."""
    if language is None:
        return None
    path = _PACKAGED_DIR / f"{language}.yml"
    if not path.is_file():
        return None
    content = path.read_text(encoding="utf-8")
    data = yaml.safe_load(content)
    return ClipPhrases.model_validate(data)

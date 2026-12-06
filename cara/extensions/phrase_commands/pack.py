from pathlib import Path
from typing import Annotated, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

type _Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
type _ArgumentValue = bool | int | float | str

_SHIPPED_PACKS = Path(__file__).parent / "packs"


class FixedPhrase(BaseModel):
    """A phrase that stands for fixed arguments, such as "louder" for a change of 10."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    phrase: _Text
    arguments: dict[_Text, _ArgumentValue]


class CommandPhrases(BaseModel):
    """How one command is said, and what Cara says once it is done.

    ``reply`` is formatted with the values the command reports; without one
    the command's effect is its confirmation.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    # None in a file that extends a pack keeps the phrases of that pack.
    phrases: tuple[_Text | FixedPhrase, ...] | None = None
    reply: _Text | None = None


class PhrasePack(BaseModel):
    """Everything that depends on the language of the phrase commands.

    ``fillers`` are words dropped from an utterance before it is compared,
    ``numbers`` the number words a phrase accepts beside digits, and
    ``commands`` the phrases by command name.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    # None in a file that extends a pack keeps the fillers of that pack.
    fillers: tuple[_Text, ...] | None = None
    numbers: dict[_Text, int] = Field(default_factory=dict)
    commands: dict[_Text, CommandPhrases] = Field(default_factory=dict)

    def extended_by(self, extension: Self) -> Self:
        """This pack with ``extension`` laid over it: mappings merge, lists replace."""
        commands = dict(self.commands)
        for name, extending in extension.commands.items():
            shipped = commands.get(name, CommandPhrases())
            phrases = (
                shipped.phrases if extending.phrases is None else extending.phrases
            )
            reply = shipped.reply if extending.reply is None else extending.reply
            commands[name] = CommandPhrases(phrases=phrases, reply=reply)
        fillers = self.fillers if extension.fillers is None else extension.fillers
        numbers = {**self.numbers, **extension.numbers}
        return type(self)(fillers=fillers, numbers=numbers, commands=commands)


def load_pack(language: str, extension_path: Path) -> PhrasePack:
    """The shipped pack of ``language``, extended by the user's file at ``extension_path``.

    Either may be missing: a language Cara ships no pack for works with the
    user's file alone. Raises ``FileNotFoundError`` when both are.
    """
    shipped = _read_pack(_SHIPPED_PACKS / f"{language}.yml")
    extension = _read_pack(extension_path)
    if extension is None:
        if shipped is None:
            raise FileNotFoundError(
                f"No phrase pack for the language {language!r}: write one to "
                f"{extension_path}"
            )
        return shipped
    if shipped is None:
        return extension
    return shipped.extended_by(extension)


def _read_pack(path: Path) -> PhrasePack | None:
    try:
        content = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    try:
        data = yaml.safe_load(content)
        return PhrasePack.model_validate(data or {})
    except (yaml.YAMLError, ValueError) as error:
        raise ValueError(f"Invalid phrase pack {path}: {error}") from error

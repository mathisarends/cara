import re
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from typing import Annotated, ClassVar

from harnessed.kernel import Emit, Key
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from cara.situation import RoomLabel
from cara.speech import SpeechRecognition

_MAX_KEYTERMS = 24
type _Phrase = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class CommandRule(BaseModel):
    """A named shortcut. Plugins define their own actions and extra slots."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    placeholders: ClassVar[tuple[str, ...]] = ("{room}",)
    phrases: tuple[_Phrase, ...] = Field(min_length=1)
    room: RoomLabel | None = None

    @field_validator("phrases")
    @classmethod
    def _check_templates(cls, phrases: tuple[str, ...]) -> tuple[str, ...]:
        for phrase in phrases:
            slots = re.findall(r"\{[^{}]*\}|[{}]", phrase)
            if any(slot not in cls.placeholders for slot in slots):
                allowed = ", ".join(cls.placeholders)
                raise ValueError(
                    f"Invalid placeholder in {phrase!r}. Allowed: {allowed}"
                )
            if not _normalize(phrase):
                raise ValueError("A command phrase cannot be empty")
        return phrases

    def templates(
        self, source_room: str | None, target_room: str | None
    ) -> tuple[str, ...]:
        if self.room is not None and self.room != target_room:
            return ()
        if target_room is None:
            return tuple(p for p in self.phrases if "{room}" not in p)
        if self.room is None and target_room != source_room:
            return tuple(p for p in self.phrases if "{room}" in p)
        return self.phrases


@dataclass(frozen=True, slots=True)
class VoiceCommand:
    summary: str
    execute: Callable[[], Awaitable[None]]


class CommandCatalog:
    def __init__(self) -> None:
        self._commands: dict[str, VoiceCommand | None] = {}
        self._keyterms: dict[str, None] = {}
        self._variants: list[Callable[[str], VoiceCommand | None]] = []

    def add(
        self,
        phrases: Iterable[str],
        command: VoiceCommand,
        *,
        keyterm: str | None = None,
    ) -> None:
        for phrase in phrases:
            key = _normalize(phrase)
            if not key:
                continue
            if self._commands.setdefault(key, command) is not command:
                self._commands[key] = None
        if keyterm and len(self._keyterms) < _MAX_KEYTERMS:
            self._keyterms[keyterm] = None

    def add_variant(self, resolve: Callable[[str], VoiceCommand | None]) -> None:
        self._variants.append(resolve)

    @property
    def keyterms(self) -> tuple[str, ...]:
        return tuple(self._keyterms)

    @property
    def phrases(self) -> tuple[str, ...]:
        return tuple(key for key, command in self._commands.items() if command)

    def match(self, transcript: str) -> VoiceCommand | None:
        key = _normalize(transcript)
        if key in self._commands:
            return self._commands[key]
        match = None
        for resolve in self._variants:
            candidate = resolve(key)
            if candidate is None:
                continue
            if match is not None and candidate is not match:
                return None
            match = candidate
        return match


@dataclass(frozen=True, slots=True)
class CollectCommands(Emit):
    room_id: str | None
    catalog: CommandCatalog
    rules: tuple[CommandRule, ...]


type CommandSource = Callable[[str | None], Awaitable[CommandCatalog]]
type CommandRecognition = Callable[
    [CommandCatalog, SpeechRecognition], SpeechRecognition
]
COMMAND_RECOGNITION = Key[CommandRecognition]("cara.voice.command_recognition")


def _normalize(text: str) -> str:
    return " ".join(text.strip().rstrip(".!").replace(",", " ").lower().split())

from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass

from harnessed.kernel import Emit, Key

from cara.speech import SpeechRecognition

_MAX_KEYTERMS = 24


@dataclass(frozen=True, slots=True)
class VoiceCommand:
    """A device operation bound to a specific target, still safe to discard."""

    summary: str
    execute: Callable[[], Awaitable[None]]


class CommandCatalog:
    """The phrases available for one turn, shared by speech and action selection."""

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
            # A collision stays ambiguous even if a third provider registers it.
            if self._commands.setdefault(key, command) is not command:
                self._commands[key] = None
        if keyterm and len(self._keyterms) < _MAX_KEYTERMS:
            self._keyterms[keyterm] = None

    def add_variant(self, resolve: Callable[[str], VoiceCommand | None]) -> None:
        """Resolve domain-specific transcription variants after exact matching."""
        self._variants.append(resolve)

    @property
    def keyterms(self) -> tuple[str, ...]:
        """A bounded vocabulary of names for general speech recognition."""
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
    """Plugins contribute commands from cached device state before capture."""

    room_id: str | None
    catalog: CommandCatalog


type CommandSource = Callable[[str | None], Awaitable[CommandCatalog]]
type CommandRecognition = Callable[
    [CommandCatalog, SpeechRecognition], SpeechRecognition
]
COMMAND_RECOGNITION = Key[CommandRecognition]("cara.voice.command_recognition")


def _normalize(text: str) -> str:
    # Preserve questions, negation, extra clauses and word boundaries.
    return " ".join(text.strip().rstrip(".!").replace(",", " ").lower().split())

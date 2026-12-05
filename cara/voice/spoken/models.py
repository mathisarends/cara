from dataclasses import dataclass
from uuid import UUID

from cara.speech import SpeakerMatch
from cara.voice.activation import ActivationKind


@dataclass(frozen=True, slots=True)
class TurnRef:
    id: UUID


@dataclass(frozen=True, slots=True)
class StartTurn:
    activation: ActivationKind
    # Where the turn's input begins in the captured audio; ``None`` starts at
    # live audio.
    pre_roll_sequence: int | None = None
    room_id: str | None = None


@dataclass(frozen=True, slots=True)
class StartedTurn:
    turn: TurnRef


@dataclass(frozen=True, slots=True)
class Interruption:
    """The user took the floor while the assistant was responding."""

    # Where the user took the floor in the captured audio.
    sequence: int
    # How much of the response's audio had played by then.
    played_seconds: float


@dataclass(frozen=True, slots=True)
class ConversationStarted:
    pass


@dataclass(frozen=True, slots=True)
class ConversationEnded:
    reason: str


@dataclass(frozen=True, slots=True)
class TurnStarted:
    """A turn the backend started itself, or confirms after ``start_turn``."""

    turn: TurnRef


@dataclass(frozen=True, slots=True)
class InputSpeechStarted:
    """The backend heard speech in the turn's input."""

    turn: TurnRef


@dataclass(frozen=True, slots=True)
class TranscriptCompleted:
    """The user's part of the turn is over; the assistant takes it from here."""

    turn: TurnRef
    speaker: SpeakerMatch | None = None


@dataclass(frozen=True, slots=True)
class AssistantTextStarted:
    turn: TurnRef


@dataclass(frozen=True, slots=True)
class AssistantToolStarted:
    turn: TurnRef
    name: str


@dataclass(frozen=True, slots=True)
class AssistantToolCompleted:
    turn: TurnRef
    name: str


@dataclass(frozen=True, slots=True)
class TurnCompleted:
    """The turn ended normally or was cancelled."""

    turn: TurnRef


@dataclass(frozen=True, slots=True)
class TurnDiscarded:
    """The turn ended because the user never said anything."""

    turn: TurnRef


@dataclass(frozen=True, slots=True)
class TurnFailed:
    turn: TurnRef
    message: str


@dataclass(frozen=True, slots=True)
class SessionClosed:
    reason: str


type BackendEvent = (
    ConversationStarted
    | ConversationEnded
    | TurnStarted
    | InputSpeechStarted
    | TranscriptCompleted
    | AssistantTextStarted
    | AssistantToolStarted
    | AssistantToolCompleted
    | TurnCompleted
    | TurnDiscarded
    | TurnFailed
    | SessionClosed
)


@dataclass(frozen=True, slots=True)
class BackendAudioFrame:
    turn: TurnRef
    pcm: bytes


@dataclass(frozen=True, slots=True)
class BackendAudioEnd:
    """The backend has produced all audio of the turn's response."""

    turn: TurnRef


type BackendAudio = BackendAudioFrame | BackendAudioEnd

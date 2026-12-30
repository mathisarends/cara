from dataclasses import dataclass
from uuid import UUID

from cara.voice.activation import ActivationKind


@dataclass(frozen=True, slots=True)
class TurnRef:
    id: UUID


@dataclass(frozen=True, slots=True)
class StartTurn:
    activation: ActivationKind
    pre_roll_sequence: int | None = None
    room_id: str | None = None


@dataclass(frozen=True, slots=True)
class StartedTurn:
    turn: TurnRef


@dataclass(frozen=True, slots=True)
class Interruption:
    sequence: int
    played_seconds: float


@dataclass(frozen=True, slots=True)
class ConversationStarted:
    pass


@dataclass(frozen=True, slots=True)
class ConversationEnded:
    reason: str


@dataclass(frozen=True, slots=True)
class TurnStarted:
    turn: TurnRef


@dataclass(frozen=True, slots=True)
class InputTimeoutWarning:
    turn: TurnRef
    expires_at: float


@dataclass(frozen=True, slots=True)
class InputSpeechStarted:
    turn: TurnRef


@dataclass(frozen=True, slots=True)
class TranscriptCompleted:
    turn: TurnRef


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
    turn: TurnRef


@dataclass(frozen=True, slots=True)
class TurnDiscarded:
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
    | InputTimeoutWarning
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
    turn: TurnRef


type BackendAudio = BackendAudioFrame | BackendAudioEnd

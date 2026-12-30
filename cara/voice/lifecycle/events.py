from collections.abc import Callable
from dataclasses import dataclass
from uuid import UUID

from harnessed.kernel import Emit

from cara.audio import AudioPlayback


@dataclass(frozen=True, slots=True)
class VoiceLifecycleEvent(Emit):
    pass


@dataclass(frozen=True, slots=True)
class VoiceOpening(Emit):
    playback: AudioPlayback
    observe_speech: Callable[[], Callable[[UUID], float]] | None = None


@dataclass(frozen=True, slots=True)
class SessionStarted(VoiceLifecycleEvent):
    pass


@dataclass(frozen=True, slots=True)
class SessionStopped(VoiceLifecycleEvent):
    pass


@dataclass(frozen=True, slots=True)
class WakeWordDetected(VoiceLifecycleEvent):
    name: str
    score: float
    sequence: int


@dataclass(frozen=True, slots=True)
class UserTurnStarted(VoiceLifecycleEvent):
    turn_id: UUID


@dataclass(frozen=True, slots=True)
class ListeningTimeoutWarning(VoiceLifecycleEvent):
    turn_id: UUID
    expires_at: float


@dataclass(frozen=True, slots=True)
class UserSpeechStarted(VoiceLifecycleEvent):
    turn_id: UUID


@dataclass(frozen=True, slots=True)
class UserSpeechEnded(VoiceLifecycleEvent):
    turn_id: UUID


@dataclass(frozen=True, slots=True)
class AssistantTurnStarted(VoiceLifecycleEvent):
    turn_id: UUID


@dataclass(frozen=True, slots=True)
class AssistantTextStarted(VoiceLifecycleEvent):
    turn_id: UUID


@dataclass(frozen=True, slots=True)
class AssistantToolStarted(VoiceLifecycleEvent):
    turn_id: UUID
    name: str


@dataclass(frozen=True, slots=True)
class AssistantToolCompleted(VoiceLifecycleEvent):
    turn_id: UUID
    name: str


@dataclass(frozen=True, slots=True)
class AssistantSpeechStarted(VoiceLifecycleEvent):
    turn_id: UUID


@dataclass(frozen=True, slots=True)
class AssistantSpeechCompleted(VoiceLifecycleEvent):
    turn_id: UUID


@dataclass(frozen=True, slots=True)
class VoiceTurnInterrupted(VoiceLifecycleEvent):
    turn_id: UUID


@dataclass(frozen=True, slots=True)
class VoiceTurnTimedOut(VoiceLifecycleEvent):
    turn_id: UUID


@dataclass(frozen=True, slots=True)
class VoiceTurnFailed(VoiceLifecycleEvent):
    turn_id: UUID
    message: str


@dataclass(frozen=True, slots=True)
class VoiceTurnEnded(VoiceLifecycleEvent):
    turn_id: UUID


@dataclass(frozen=True, slots=True)
class VoiceConversationStarted(VoiceLifecycleEvent):
    pass


@dataclass(frozen=True, slots=True)
class VoiceConversationEnded(VoiceLifecycleEvent):
    reason: str

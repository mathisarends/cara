from collections.abc import Callable
from dataclasses import dataclass
from uuid import UUID

from harnessed.kernel import Emit

from cara.audio.ports import AudioPlayback
from cara.speech.ports import SpeakerMatch


@dataclass(frozen=True, slots=True)
class VoiceLifecycleEvent(Emit):
    """An ordered notification from the voice interaction."""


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
    """The microphone is open for the user's part of a turn."""

    turn_id: UUID


@dataclass(frozen=True, slots=True)
class UserSpeechStarted(VoiceLifecycleEvent):
    """The backend heard the user speak, as opposed to an open microphone."""

    turn_id: UUID


@dataclass(frozen=True, slots=True)
class UserSpeechEnded(VoiceLifecycleEvent):
    turn_id: UUID
    speaker: SpeakerMatch | None = None


@dataclass(frozen=True, slots=True)
class AssistantTurnStarted(VoiceLifecycleEvent):
    """The assistant is working on its response to the turn."""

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
    """The first chunk of the assistant's response reached the output."""

    turn_id: UUID


@dataclass(frozen=True, slots=True)
class AssistantSpeechCompleted(VoiceLifecycleEvent):
    """The output played the assistant's complete response."""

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

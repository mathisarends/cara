from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Protocol
from uuid import UUID

from harnessed.kernel import Key

from cara.audio import AudioFormat


class RecordingRole(StrEnum):
    USER = "user"
    ASSISTANT = "assistant"


@dataclass(frozen=True, slots=True)
class RecordedConversation:
    id: UUID
    started_at: datetime


@dataclass(frozen=True, slots=True)
class VoiceRecording:
    """One side of a voice turn: what the recognizer heard or the user was told.

    The user's audio is the input the recognizer received, after echo
    cancellation, and ``text`` its transcript, empty when it heard nothing.
    The assistant's audio is the synthesized speech and ``text`` the phrases
    it was synthesized from. An interrupted recording ends where synthesis
    or listening stopped, not where playback did.
    """

    role: RecordingRole
    conversation: RecordedConversation
    turn_id: UUID
    started_at: datetime
    audio_format: AudioFormat
    pcm: bytes
    text: str
    room_id: str | None = None
    speaker: str | None = None
    interrupted: bool = False
    # The trace of the voice turn, to find what the model saw and answered.
    trace_id: str | None = None


class VoiceRecorder(Protocol):
    def record(self, recording: VoiceRecording) -> str | None:
        """Keep the recording and return where its audio will be.

        Must return without waiting for storage. Returns None when the
        recording is dropped.
        """


VOICE_RECORDER = Key[VoiceRecorder]("cara.voice.recorder")

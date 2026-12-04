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
    or listening stopped, not where playback did. When the user spoke over
    the assistant, ``heard_text`` estimates the part of ``text`` that played
    before; it is None when nobody spoke over it or the estimate is unknown.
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
    heard_text: str | None = None


class VoiceRecorder(Protocol):
    def record(self, recording: VoiceRecording) -> str | None:
        """Keep the recording and return where its audio will be.

        Must return without waiting for storage. Returns None when the
        recording is dropped.
        """


VOICE_RECORDER = Key[VoiceRecorder]("cara.voice.recorder")

import io
import wave
from datetime import datetime
from typing import TYPE_CHECKING
from uuid import UUID

from pydantic import BaseModel

from cara.voice import RecordingRole, VoiceRecording

if TYPE_CHECKING:
    from minio import Minio


class RecordingMetadata(BaseModel):
    """What is known about a recording, stored as JSON next to its WAV file."""

    role: RecordingRole
    text: str
    conversation_id: UUID
    conversation_started_at: datetime
    turn_id: UUID
    started_at: datetime
    duration_seconds: float
    sample_rate: int
    room_id: str | None
    speaker: str | None
    interrupted: bool
    heard_text: str | None


class RecordingArchive:
    """Stores each recording as a WAV file and its metadata in an S3 bucket.

    One folder per conversation keeps a conversation's turns together, and
    the user's and the assistant's side of a turn share the turn's ID:
    ``2026-12-04/21-15-03_3f2a1b9c/21-15-04_7c1d2e3f_user.wav``. The folder's
    ``conversation.wav`` holds all of its turns joined to listen through.
    """

    def __init__(self, s3_client: Minio, bucket: str) -> None:
        self._s3_client = s3_client
        self._bucket = bucket

    def ensure_bucket(self) -> None:
        if not self._s3_client.bucket_exists(self._bucket):
            self._s3_client.make_bucket(self._bucket)

    def store(self, recording: VoiceRecording) -> str:
        """Upload the recording; return the key both files share, without extension."""
        key = object_key(recording)
        audio = _wav(recording)
        metadata = _metadata(recording)
        self._put(f"{key}.wav", audio, "audio/wav")
        self._put(f"{key}.json", metadata, "application/json")
        return key

    def store_conversation(self, recording: VoiceRecording, audio: bytes) -> None:
        """Replace the joined audio of the recording's conversation."""
        folder = _conversation_folder(recording)
        self._put(f"{folder}/conversation.wav", audio, "audio/wav")

    def _put(self, name: str, content: bytes, content_type: str) -> None:
        data = io.BytesIO(content)
        self._s3_client.put_object(
            self._bucket, name, data, len(content), content_type=content_type
        )


def object_key(recording: VoiceRecording) -> str:
    """The key the recording's WAV and JSON file share, without extension."""
    folder = _conversation_folder(recording)
    name = (
        f"{recording.started_at:%H-%M-%S}_{recording.turn_id.hex[:8]}_{recording.role}"
    )
    return f"{folder}/{name}"


def _conversation_folder(recording: VoiceRecording) -> str:
    conversation = recording.conversation
    return (
        f"{conversation.started_at:%Y-%m-%d}/"
        f"{conversation.started_at:%H-%M-%S}_{conversation.id.hex[:8]}"
    )


def _wav(recording: VoiceRecording) -> bytes:
    audio_format = recording.audio_format
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav_file:
        wav_file.setnchannels(audio_format.channels)
        wav_file.setsampwidth(audio_format.sample_width)
        wav_file.setframerate(audio_format.sample_rate)
        wav_file.writeframes(recording.pcm)
    return buffer.getvalue()


def _metadata(recording: VoiceRecording) -> bytes:
    audio_format = recording.audio_format
    bytes_per_second = (
        audio_format.sample_rate * audio_format.channels * audio_format.sample_width
    )
    metadata = RecordingMetadata(
        role=recording.role,
        text=recording.text,
        conversation_id=recording.conversation.id,
        conversation_started_at=recording.conversation.started_at,
        turn_id=recording.turn_id,
        started_at=recording.started_at,
        duration_seconds=round(len(recording.pcm) / bytes_per_second, 3),
        sample_rate=audio_format.sample_rate,
        room_id=recording.room_id,
        speaker=recording.speaker,
        interrupted=recording.interrupted,
        heard_text=recording.heard_text,
    )
    return metadata.model_dump_json(indent=2).encode()

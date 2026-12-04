import logging
from collections.abc import AsyncGenerator, AsyncIterator
from datetime import datetime

from cara.audio import AudioFormat
from cara.voice.recording import (
    RecordedConversation,
    RecordingRole,
    VoiceRecorder,
    VoiceRecording,
)
from cara.voice.tracing import VoiceTurnTrace

from .models import TurnRef

logger = logging.getLogger(__name__)


class TurnRecording:
    """Collects one side of a voice turn and hands it to the recorder once.

    The turn's trace learns where the audio is stored.
    """

    def __init__(
        self,
        recorder: VoiceRecorder,
        conversation: RecordedConversation,
        turn: TurnRef,
        *,
        role: RecordingRole,
        audio_format: AudioFormat,
        room_id: str | None,
        voice_trace: VoiceTurnTrace,
    ) -> None:
        self._recorder = recorder
        self._voice_trace = voice_trace
        self._conversation = conversation
        self._turn = turn
        self._role = role
        self._audio_format = audio_format
        self._room_id = room_id
        self._started_at = datetime.now().astimezone()
        self._pcm = bytearray()
        self._text: list[str] = []
        self._finished = False

    async def collect_text(self, phrases: AsyncIterator[str]) -> AsyncGenerator[str]:
        async for phrase in phrases:
            self.add_text(phrase)
            yield phrase

    def add_audio(self, pcm: bytes) -> None:
        self._pcm.extend(pcm)

    def add_text(self, text: str) -> None:
        if text.strip():
            self._text.append(text.strip())

    def finish(self, *, interrupted: bool, speaker: str | None = None) -> None:
        if self._finished:
            return
        self._finished = True
        if not self._pcm:
            return
        recording = VoiceRecording(
            role=self._role,
            conversation=self._conversation,
            turn_id=self._turn.id,
            started_at=self._started_at,
            audio_format=self._audio_format,
            pcm=bytes(self._pcm),
            text=" ".join(self._text),
            room_id=self._room_id,
            speaker=speaker,
            interrupted=interrupted,
            trace_id=self._voice_trace.trace_id,
        )
        try:
            location = self._recorder.record(recording)
            if location is not None:
                self._voice_trace.recorded(self._role, location, recording.text)
        except Exception:
            # A recorder fault must never end the turn it records.
            logger.exception(
                "Could not record the %s side of turn %s", self._role, self._turn.id
            )

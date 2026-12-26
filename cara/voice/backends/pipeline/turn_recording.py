from __future__ import annotations

import logging
from collections.abc import AsyncGenerator, AsyncIterator
from datetime import datetime
from typing import Protocol

from harnessed.tracing import Span

from cara.audio import AudioFormat
from cara.voice.backends import TurnRef
from cara.voice.recordings import (
    RecordedConversation,
    RecordingRole,
    VoiceRecorder,
    VoiceRecording,
)
from cara.voice.tracing import record_audio

logger = logging.getLogger(__name__)


class StartRecording(Protocol):
    def __call__(
        self,
        turn: TurnRef,
        role: RecordingRole,
        audio_format: AudioFormat,
        *,
        turn_span: Span,
    ) -> TurnRecording | None: ...


class TurnRecording:
    def __init__(
        self,
        recorder: VoiceRecorder,
        conversation: RecordedConversation,
        turn: TurnRef,
        *,
        role: RecordingRole,
        audio_format: AudioFormat,
        room_id: str | None,
        turn_span: Span,
    ) -> None:
        self._recorder = recorder
        self._turn_span = turn_span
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

    def finish(
        self,
        *,
        interrupted: bool,
        speaker: str | None = None,
        heard_text: str | None = None,
    ) -> None:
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
            heard_text=heard_text.strip() if heard_text is not None else None,
        )
        try:
            location = self._recorder.record(recording)
            if location is not None:
                record_audio(self._turn_span, self._role, location)
        except Exception:
            logger.exception(
                "Could not record the %s side of turn %s", self._role, self._turn.id
            )

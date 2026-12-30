import json
from contextlib import AbstractContextManager
from dataclasses import asdict
from typing import Any
from uuid import UUID

from harnessed.models import InputOrigin
from harnessed.tracing import Span, span

from .speech_check import SpeechFinding, check_speech

VOICE_TURN_SPAN = "cara.voice_turn"
VOICE_TURN_ID = "cara.voice.turn_id"
VOICE_CONVERSATION_ID = "cara.voice.conversation_id"
VOICE_INITIATED_BY = "cara.voice.initiated_by"
VOICE_TRANSCRIPT = "cara.voice.transcript"
VOICE_SPOKEN_TEXT = "cara.voice.spoken_text"
VOICE_FIRST_TEXT_MS = "cara.voice.first_text_ms"
VOICE_SPEECH_FINDINGS = "cara.voice.speech_findings"


def voice_turn_span(
    turn_id: UUID, *, conversation_id: UUID, initiated_by: InputOrigin
) -> AbstractContextManager[Span]:
    attributes: dict[str, Any] = {
        "openinference.span.kind": "CHAIN",
        VOICE_TURN_ID: str(turn_id),
        VOICE_INITIATED_BY: "user" if initiated_by is InputOrigin.USER else "assistant",
        VOICE_CONVERSATION_ID: str(conversation_id),
    }
    return span(VOICE_TURN_SPAN, **attributes)


def record_heard(turn_span: Span, transcript: str) -> None:
    turn_span.set_attribute(VOICE_TRANSCRIPT, transcript)
    turn_span.set_attribute("input.value", transcript)
    turn_span.set_attribute("input.mime_type", "text/plain")


def record_thread(turn_span: Span, thread_id: str) -> None:
    turn_span.set_attribute("session.id", thread_id)


def record_spoken(turn_span: Span, text: str) -> list[SpeechFinding]:
    findings = check_speech(text)
    turn_span.set_attribute(VOICE_SPOKEN_TEXT, text)
    turn_span.set_attribute("output.value", text)
    turn_span.set_attribute("output.mime_type", "text/plain")
    rows = [asdict(finding) for finding in findings]
    listed = json.dumps(rows, ensure_ascii=False)
    turn_span.set_attribute(VOICE_SPEECH_FINDINGS, listed)
    return findings

"""The span of a voice turn: what was heard and said, and where its audio is.

The span opens through harnessed's tracer, so it records only while a tracer
is installed. The agent turns that the voice turn starts become its children.
"""

import json
from contextlib import AbstractContextManager
from dataclasses import asdict
from typing import Any
from uuid import UUID

from harnessed.tracing import Span, span

from .acknowledgement import AcknowledgementOutcome
from .recording import RecordingRole
from .speech_check import SpeechFinding, check_speech

VOICE_TURN_SPAN = "cara.voice_turn"
VOICE_TURN_ID = "cara.voice.turn_id"
VOICE_CONVERSATION_ID = "cara.voice.conversation_id"
VOICE_ROOM_ID = "cara.voice.room_id"
VOICE_INITIATED_BY = "cara.voice.initiated_by"
VOICE_TRANSCRIPT = "cara.voice.transcript"
VOICE_SPEAKER = "cara.voice.speaker"
VOICE_SPOKEN_TEXT = "cara.voice.spoken_text"
VOICE_USER_AUDIO = "cara.voice.user_audio"
VOICE_ASSISTANT_AUDIO = "cara.voice.assistant_audio"
# From the final transcript, or the start of a turn Cara begins herself, to
# the first synthesized audio: the wait the user hears.
VOICE_FIRST_AUDIO_MS = "cara.voice.first_audio_ms"
# From the same start to the first text ready to speak: the model's share of the wait.
VOICE_FIRST_TEXT_MS = "cara.voice.first_text_ms"
# What in the spoken text a listener would stumble over, as a JSON list.
VOICE_SPEECH_FINDINGS = "cara.voice.speech_findings"
# What became of the acknowledgement, its text when known, and when it settled.
VOICE_ACKNOWLEDGEMENT_OUTCOME = "cara.voice.acknowledgement_outcome"
VOICE_ACKNOWLEDGEMENT = "cara.voice.acknowledgement"
VOICE_ACKNOWLEDGEMENT_MS = "cara.voice.acknowledgement_ms"
# The direct command the transcript was recognized as, and what it did or why
# it failed. Absent when the model answered the turn on its own.
VOICE_COMMAND = "cara.voice.command"
VOICE_COMMAND_RESULT = "cara.voice.command_result"
# On the span of the acknowledgement itself: what its model wrote, and why
# that was used or not (usable, skip, too long, stopped: <reason>).
ACKNOWLEDGEMENT_RAW_TEXT = "cara.acknowledgement.raw_text"
ACKNOWLEDGEMENT_VERDICT = "cara.acknowledgement.verdict"


def voice_turn_span(
    turn_id: UUID,
    *,
    conversation_id: UUID | None,
    room_id: str | None,
    initiated_by: RecordingRole,
) -> AbstractContextManager[Span]:
    """Open the span that the voice turn and the agent turns it starts run in."""
    attributes: dict[str, Any] = {
        "openinference.span.kind": "CHAIN",
        VOICE_TURN_ID: str(turn_id),
        VOICE_INITIATED_BY: initiated_by.value,
        VOICE_CONVERSATION_ID: str(conversation_id) if conversation_id else None,
        VOICE_ROOM_ID: room_id,
    }
    return span(VOICE_TURN_SPAN, **attributes)


def record_heard(turn_span: Span, transcript: str, speaker: str | None) -> None:
    turn_span.set_attribute(VOICE_TRANSCRIPT, transcript)
    turn_span.set_attribute("input.value", transcript)
    turn_span.set_attribute("input.mime_type", "text/plain")
    if speaker is not None:
        turn_span.set_attribute(VOICE_SPEAKER, speaker)


def record_thread(turn_span: Span, thread_id: str) -> None:
    # Phoenix groups traces into sessions by this attribute.
    turn_span.set_attribute("session.id", thread_id)


def record_spoken(turn_span: Span, text: str) -> list[SpeechFinding]:
    """Note what Cara said aloud and what in it a listener would stumble over."""
    findings = check_speech(text)
    turn_span.set_attribute(VOICE_SPOKEN_TEXT, text)
    turn_span.set_attribute("output.value", text)
    turn_span.set_attribute("output.mime_type", "text/plain")
    rows = [asdict(finding) for finding in findings]
    listed = json.dumps(rows, ensure_ascii=False)
    turn_span.set_attribute(VOICE_SPEECH_FINDINGS, listed)
    return findings


def record_acknowledgement(
    turn_span: Span,
    outcome: AcknowledgementOutcome,
    text: str | None,
    settled_ms: float,
) -> None:
    """Note what became of the turn's acknowledgement, ``settled_ms`` after it began."""
    turn_span.set_attribute(VOICE_ACKNOWLEDGEMENT_OUTCOME, outcome.value)
    turn_span.set_attribute(VOICE_ACKNOWLEDGEMENT_MS, round(settled_ms))
    if text is not None:
        turn_span.set_attribute(VOICE_ACKNOWLEDGEMENT, text)


def record_command(turn_span: Span, name: str, result: str) -> None:
    """Note which direct command the turn ran and what became of it."""
    turn_span.set_attribute(VOICE_COMMAND, name)
    turn_span.set_attribute(VOICE_COMMAND_RESULT, result)


def record_audio(turn_span: Span, role: RecordingRole, location: str) -> None:
    match role:
        case RecordingRole.USER:
            turn_span.set_attribute(VOICE_USER_AUDIO, location)
        case RecordingRole.ASSISTANT:
            turn_span.set_attribute(VOICE_ASSISTANT_AUDIO, location)

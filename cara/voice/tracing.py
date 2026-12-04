"""The span of a voice turn: what was heard and said, and where its audio is.

The span opens through harnessed's tracer, so it records only while a tracer
is installed. The agent turns that the voice turn starts become its children.
"""

from contextlib import AbstractContextManager
from uuid import UUID

from harnessed.tracing import Span, span

from .recording import RecordingRole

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


def voice_turn_span(
    turn_id: UUID,
    *,
    conversation_id: UUID | None,
    room_id: str | None,
    initiated_by: RecordingRole,
) -> AbstractContextManager[Span]:
    """Open the span that the voice turn and the agent turns it starts run in."""
    attributes = {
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


def record_audio(
    turn_span: Span, role: RecordingRole, location: str, text: str
) -> None:
    match role:
        case RecordingRole.USER:
            turn_span.set_attribute(VOICE_USER_AUDIO, location)
        case RecordingRole.ASSISTANT:
            turn_span.set_attribute(VOICE_ASSISTANT_AUDIO, location)
            turn_span.set_attribute(VOICE_SPOKEN_TEXT, text)
            turn_span.set_attribute("output.value", text)
            turn_span.set_attribute("output.mime_type", "text/plain")

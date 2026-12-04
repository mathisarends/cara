from collections.abc import Generator
from contextlib import contextmanager

from harnessed import Plugin
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.trace import Span

from cara.voice import (
    VOICE_TRACER,
    RecordingRole,
    VoiceTurnStart,
    VoiceTurnTrace,
)

from .attributes import (
    INPUT_MIME_TYPE,
    INPUT_VALUE,
    OUTPUT_MIME_TYPE,
    OUTPUT_VALUE,
    SESSION_ID,
    SPAN_KIND,
    VOICE_ASSISTANT_AUDIO,
    VOICE_CONVERSATION_ID,
    VOICE_INITIATED_BY,
    VOICE_ROOM_ID,
    VOICE_SPEAKER,
    VOICE_SPOKEN_TEXT,
    VOICE_TRANSCRIPT,
    VOICE_TURN_ID,
    VOICE_TURN_SPAN,
    VOICE_USER_AUDIO,
)


class VoiceTurnTracing(Plugin, provides=VOICE_TRACER):
    """Trace each voice turn as the root of the agent turns it starts.

    The span holds the transcript, the speaker and the links to both sides'
    audio, so a trace shows what was heard, what the model saw and answered,
    and what was said.
    """

    def __init__(self, tracer_provider: TracerProvider) -> None:
        super().__init__()
        self._tracer = tracer_provider.get_tracer("cara.voice")

    @contextmanager
    def voice_turn(self, start: VoiceTurnStart) -> Generator[VoiceTurnTrace]:
        attributes = {
            SPAN_KIND: "CHAIN",
            VOICE_TURN_ID: str(start.turn_id),
            VOICE_INITIATED_BY: start.initiated_by.value,
        }
        if start.conversation_id is not None:
            attributes[VOICE_CONVERSATION_ID] = str(start.conversation_id)
        if start.room_id is not None:
            attributes[VOICE_ROOM_ID] = start.room_id
        # Current while the turn runs, so the agent's turns become its children.
        with self._tracer.start_as_current_span(
            VOICE_TURN_SPAN, attributes=attributes
        ) as span:
            yield _SpanTrace(span)


class _SpanTrace(VoiceTurnTrace):
    def __init__(self, span: Span) -> None:
        self._span = span

    @property
    def trace_id(self) -> str | None:
        context = self._span.get_span_context()
        if not context.is_valid:
            return None
        return format(context.trace_id, "032x")

    def heard(self, transcript: str, *, speaker: str | None) -> None:
        self._span.set_attribute(VOICE_TRANSCRIPT, transcript)
        self._span.set_attribute(INPUT_VALUE, transcript)
        self._span.set_attribute(INPUT_MIME_TYPE, "text/plain")
        if speaker is not None:
            self._span.set_attribute(VOICE_SPEAKER, speaker)

    def answered_in(self, thread_id: str) -> None:
        self._span.set_attribute(SESSION_ID, thread_id)

    def recorded(self, role: RecordingRole, location: str, text: str) -> None:
        match role:
            case RecordingRole.USER:
                self._span.set_attribute(VOICE_USER_AUDIO, location)
            case RecordingRole.ASSISTANT:
                self._span.set_attribute(VOICE_ASSISTANT_AUDIO, location)
                self._span.set_attribute(VOICE_SPOKEN_TEXT, text)
                self._span.set_attribute(OUTPUT_VALUE, text)
                self._span.set_attribute(OUTPUT_MIME_TYPE, "text/plain")

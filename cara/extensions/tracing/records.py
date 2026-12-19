from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Self

from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.util.types import AttributeValue
from pydantic import BaseModel, ConfigDict, Field

from cara.voice import (
    ACKNOWLEDGEMENT_RAW_TEXT,
    ACKNOWLEDGEMENT_VERDICT,
    VOICE_ACKNOWLEDGEMENT,
    VOICE_ACKNOWLEDGEMENT_MS,
    VOICE_ACKNOWLEDGEMENT_OUTCOME,
    VOICE_ASSISTANT_AUDIO,
    VOICE_COMMAND,
    VOICE_COMMAND_FAILED,
    VOICE_COMMAND_MS,
    VOICE_CONVERSATION_ID,
    VOICE_FIRST_AUDIO_MS,
    VOICE_FIRST_TEXT_MS,
    VOICE_INITIATED_BY,
    VOICE_ROOM_ID,
    VOICE_SPEAKER,
    VOICE_SPEECH_FINDINGS,
    VOICE_SPOKEN_TEXT,
    VOICE_TRANSCRIPT,
    VOICE_TURN_ID,
    VOICE_TURN_SPAN,
    VOICE_USER_AUDIO,
)

from .attributes import (
    AGENT_TURN_SPAN,
    INPUT_VALUE,
    MODEL_SPAN,
    OUTPUT_VALUE,
    SESSION_ID,
    TOOL_SPAN,
)
from .messages import JsonText, LoggedMessage, messages_from_attributes

# Records read span attributes by their exported names and are written with
# their own field names.
_FROM_ATTRIBUTES = ConfigDict(frozen=True, validate_by_alias=True)


class ModelCallUsage(BaseModel):
    """Tokens and cost of one model call, as the provider reported them."""

    model_config = _FROM_ATTRIBUTES

    input_tokens: int | None = Field(
        default=None, validation_alias="llm.token_count.prompt"
    )
    output_tokens: int | None = Field(
        default=None, validation_alias="llm.token_count.completion"
    )
    cache_read_tokens: int | None = Field(
        default=None, validation_alias="llm.token_count.prompt_details.cache_read"
    )
    reasoning_tokens: int | None = Field(
        default=None, validation_alias="llm.token_count.completion_details.reasoning"
    )
    cost: float | None = Field(default=None, validation_alias="llm.cost.total")


class TurnUsage(BaseModel):
    """Tokens and cost of all model calls in an agent turn, summed by harnessed."""

    model_config = _FROM_ATTRIBUTES

    input_tokens: int | None = Field(
        default=None, validation_alias="harnessed.usage.input_tokens"
    )
    output_tokens: int | None = Field(
        default=None, validation_alias="harnessed.usage.output_tokens"
    )
    cache_read_tokens: int | None = Field(
        default=None, validation_alias="harnessed.usage.cache_read_tokens"
    )
    reasoning_tokens: int | None = Field(
        default=None, validation_alias="harnessed.usage.reasoning_tokens"
    )
    cost: float | None = Field(default=None, validation_alias="harnessed.usage.cost")


class ModelCallRecord(BaseModel):
    """One model request: everything the model saw and what it answered."""

    model_config = _FROM_ATTRIBUTES

    step: int | None = Field(default=None, validation_alias="harnessed.step")
    model: str | None = Field(default=None, validation_alias="llm.model_name")
    started_at: datetime
    duration_ms: int | None
    status: str
    messages: tuple[LoggedMessage, ...]
    # Older messages left out because the span ran out of attributes.
    messages_omitted: int = Field(
        default=0, validation_alias="harnessed.input_messages.omitted"
    )
    response: LoggedMessage | None
    tools: tuple[str, ...]
    usage: ModelCallUsage

    @classmethod
    def from_span(cls, span: ReadableSpan) -> Self:
        attributes = _attributes(span)
        messages = messages_from_attributes(attributes, "llm.input_messages")
        responses = messages_from_attributes(attributes, "llm.output_messages")
        tools = _offered_tools(attributes)
        usage = ModelCallUsage.model_validate(attributes)
        return cls.model_validate(
            {
                **attributes,
                "started_at": _started_at(span),
                "duration_ms": _duration_ms(span),
                "status": span.status.status_code.name,
                "messages": messages,
                "response": responses[0] if responses else None,
                "tools": tools,
                "usage": usage,
            }
        )


class ToolCallRecord(BaseModel):
    model_config = _FROM_ATTRIBUTES

    step: int | None = Field(default=None, validation_alias="harnessed.step")
    tool: str | None = Field(default=None, validation_alias="tool.name")
    call_id: str | None = Field(default=None, validation_alias="harnessed.call_id")
    started_at: datetime
    duration_ms: int | None
    status: str | None = Field(default=None, validation_alias="harnessed.tool.status")
    is_error: bool | None = Field(
        default=None, validation_alias="harnessed.tool.is_error"
    )
    arguments: JsonText = Field(default=None, validation_alias=INPUT_VALUE)
    result: JsonText = Field(default=None, validation_alias=OUTPUT_VALUE)

    @classmethod
    def from_span(cls, span: ReadableSpan) -> Self:
        return cls.model_validate(
            {
                **_attributes(span),
                "started_at": _started_at(span),
                "duration_ms": _duration_ms(span),
            }
        )


class AgentTurnRecord(BaseModel):
    """One agent turn with every model call and tool call it made, in order."""

    model_config = _FROM_ATTRIBUTES

    # For the live conversation the session is the thread.
    session_id: str | None = Field(default=None, validation_alias=SESSION_ID)
    turn_id: str | None = Field(default=None, validation_alias="harnessed.turn_id")
    started_at: datetime
    duration_ms: int | None
    outcome: str | None = Field(default=None, validation_alias="harnessed.outcome")
    input: JsonText = Field(default=None, validation_alias=INPUT_VALUE)
    output: JsonText = Field(default=None, validation_alias=OUTPUT_VALUE)
    usage: TurnUsage
    model_calls: tuple[ModelCallRecord, ...]
    tool_calls: tuple[ToolCallRecord, ...]

    @classmethod
    def from_spans(cls, turn: ReadableSpan, inner: Sequence[ReadableSpan]) -> Self:
        """Assemble the turn from its span and the spans that ran inside it."""
        attributes = _attributes(turn)
        model_calls = [
            ModelCallRecord.from_span(span) for span in inner if span.name == MODEL_SPAN
        ]
        tool_calls = [
            ToolCallRecord.from_span(span) for span in inner if span.name == TOOL_SPAN
        ]
        usage = TurnUsage.model_validate(attributes)
        return cls.model_validate(
            {
                **attributes,
                "started_at": _started_at(turn),
                "duration_ms": _duration_ms(turn),
                "usage": usage,
                "model_calls": model_calls,
                "tool_calls": tool_calls,
            }
        )


class VoiceTurnRecord(BaseModel):
    """What was heard and said in a voice turn, with links to both sides' audio."""

    model_config = _FROM_ATTRIBUTES

    turn_id: str = Field(validation_alias=VOICE_TURN_ID)
    conversation_id: str | None = Field(
        default=None, validation_alias=VOICE_CONVERSATION_ID
    )
    thread_id: str | None = Field(default=None, validation_alias=SESSION_ID)
    room_id: str | None = Field(default=None, validation_alias=VOICE_ROOM_ID)
    initiated_by: str = Field(validation_alias=VOICE_INITIATED_BY)
    started_at: datetime
    duration_ms: int | None
    speaker: str | None = Field(default=None, validation_alias=VOICE_SPEAKER)
    transcript: str | None = Field(default=None, validation_alias=VOICE_TRANSCRIPT)
    command: str | None = Field(default=None, validation_alias=VOICE_COMMAND)
    command_failed: bool | None = Field(
        default=None, validation_alias=VOICE_COMMAND_FAILED
    )
    command_ms: int | None = Field(default=None, validation_alias=VOICE_COMMAND_MS)
    user_audio: str | None = Field(default=None, validation_alias=VOICE_USER_AUDIO)
    spoken_text: str | None = Field(default=None, validation_alias=VOICE_SPOKEN_TEXT)
    assistant_audio: str | None = Field(
        default=None, validation_alias=VOICE_ASSISTANT_AUDIO
    )
    # What in spoken_text would trip up a listener, such as a file path.
    speech_findings: JsonText = Field(
        default=None, validation_alias=VOICE_SPEECH_FINDINGS
    )
    # What became of the acknowledgement: spoken, silent, late or failed; its
    # text when known; and when it settled, from the final transcript.
    acknowledgement_outcome: str | None = Field(
        default=None, validation_alias=VOICE_ACKNOWLEDGEMENT_OUTCOME
    )
    acknowledgement: str | None = Field(
        default=None, validation_alias=VOICE_ACKNOWLEDGEMENT
    )
    acknowledgement_ms: int | None = Field(
        default=None, validation_alias=VOICE_ACKNOWLEDGEMENT_MS
    )
    # Why the acknowledgement model's words were used or not, such as skip or
    # stopped, and what it wrote: the cause of a silent acknowledgement.
    acknowledgement_verdict: str | None = Field(
        default=None, validation_alias=ACKNOWLEDGEMENT_VERDICT
    )
    acknowledgement_raw_text: str | None = Field(
        default=None, validation_alias=ACKNOWLEDGEMENT_RAW_TEXT
    )
    # From the final transcript to the first text ready to speak.
    first_text_ms: int | None = Field(
        default=None, validation_alias=VOICE_FIRST_TEXT_MS
    )
    # From the final transcript to the first synthesized audio.
    first_audio_ms: int | None = Field(
        default=None, validation_alias=VOICE_FIRST_AUDIO_MS
    )

    @classmethod
    def from_spans(
        cls, turn: ReadableSpan, acknowledgement: ReadableSpan | None
    ) -> Self:
        """Assemble the turn from its span and that of its acknowledgement, if any."""
        acknowledged: Mapping[str, AttributeValue] = {}
        if acknowledgement is not None:
            acknowledged = _attributes(acknowledgement)
        return cls.model_validate(
            {
                **acknowledged,
                **_attributes(turn),
                "started_at": _started_at(turn),
                "duration_ms": _duration_ms(turn),
            }
        )


class TraceRecord(BaseModel):
    """One line of the turn log: a voice turn, the agent turns in it, or both.

    An agent turn that ends after its voice turn, such as one the user spoke
    over and continued later, follows in a line of its own with the same
    ``trace_id``.
    """

    model_config = ConfigDict(frozen=True)

    trace_id: str
    started_at: datetime
    voice: VoiceTurnRecord | None
    agent_turns: tuple[AgentTurnRecord, ...]

    @classmethod
    def from_spans(cls, trace_id: int, spans: Sequence[ReadableSpan]) -> Self:
        ordered = sorted(spans, key=_start_time)
        voice_turn = None
        acknowledgement = None
        agent_turns = []
        for span in ordered:
            if span.name == VOICE_TURN_SPAN:
                voice_turn = span
            elif span.name == AGENT_TURN_SPAN:
                inner = _inside_turn(span, ordered)
                agent_turn = AgentTurnRecord.from_spans(span, inner)
                agent_turns.append(agent_turn)
            elif acknowledgement is None and ACKNOWLEDGEMENT_VERDICT in _attributes(
                span
            ):
                acknowledgement = span
        voice = None
        if voice_turn is not None:
            voice = VoiceTurnRecord.from_spans(voice_turn, acknowledgement)
        return cls(
            trace_id=format(trace_id, "032x"),
            started_at=_started_at(ordered[0]),
            voice=voice,
            agent_turns=tuple(agent_turns),
        )


_NANOSECONDS_PER_MILLISECOND = 1_000_000
_NANOSECONDS_PER_SECOND = 1_000_000_000
_TOOLS_PREFIX = "llm.tools."


class _ToolSchema(BaseModel):
    name: str


def _attributes(span: ReadableSpan) -> Mapping[str, AttributeValue]:
    return span.attributes or {}


def _started_at(span: ReadableSpan) -> datetime:
    seconds = _start_time(span) / _NANOSECONDS_PER_SECOND
    return datetime.fromtimestamp(seconds).astimezone()


def _duration_ms(span: ReadableSpan) -> int | None:
    if span.start_time is None or span.end_time is None:
        return None
    return (span.end_time - span.start_time) // _NANOSECONDS_PER_MILLISECOND


def _inside_turn(
    turn: ReadableSpan, spans: Sequence[ReadableSpan]
) -> list[ReadableSpan]:
    """The model and tool spans of this turn, not of a turn nested in its tools."""
    turn_id = _attributes(turn).get("harnessed.turn_id")
    return [
        span for span in spans if _attributes(span).get("harnessed.turn_id") == turn_id
    ]


def _offered_tools(attributes: Mapping[str, AttributeValue]) -> list[str]:
    # llm.tools.<index>.tool.json_schema
    keys = [key for key in attributes if key.startswith(_TOOLS_PREFIX)]
    keys.sort(key=_tool_index)
    names = []
    for key in keys:
        try:
            schema = _ToolSchema.model_validate_json(str(attributes[key]))
        except ValueError:
            # A schema longer than the content limit arrives cut off.
            continue
        names.append(schema.name)
    return names


def _tool_index(key: str) -> int:
    index = key.removeprefix(_TOOLS_PREFIX).partition(".")[0]
    return int(index) if index.isdigit() else -1


def _start_time(span: ReadableSpan) -> int:
    return span.start_time or 0

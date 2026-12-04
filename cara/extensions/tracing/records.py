from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from opentelemetry.sdk.trace import ReadableSpan

from .messages import LoggedMessage, messages_from_attributes, parse_json_text

TURN_SPAN = "harnessed.turn"


@dataclass(frozen=True, slots=True)
class TokenUsage:
    input_tokens: int | None
    output_tokens: int | None
    cache_read_tokens: int | None
    reasoning_tokens: int | None
    cost: float | None


@dataclass(frozen=True, slots=True)
class ModelCallRecord:
    """One model request: everything the model saw and what it answered."""

    step: int | None
    model: str | None
    started_at: str
    duration_ms: int | None
    status: str
    messages: tuple[LoggedMessage, ...]
    # Older messages left out because the span ran out of attributes.
    messages_omitted: int
    response: LoggedMessage | None
    tools: tuple[str | None, ...]
    usage: TokenUsage


@dataclass(frozen=True, slots=True)
class ToolCallRecord:
    step: int | None
    tool: str | None
    call_id: str | None
    started_at: str
    duration_ms: int | None
    status: str | None
    is_error: bool | None
    arguments: Any
    result: Any


@dataclass(frozen=True, slots=True)
class TurnRecord:
    """One finished turn with every model call and tool call it made, in order."""

    # For the live conversation the session is the thread.
    session_id: str | None
    turn_id: str | None
    trace_id: str
    started_at: str
    duration_ms: int | None
    outcome: str | None
    input: Any
    output: Any
    usage: TokenUsage
    model_calls: tuple[ModelCallRecord, ...]
    tool_calls: tuple[ToolCallRecord, ...]


def record_turn(turn: ReadableSpan, inner: list[ReadableSpan]) -> TurnRecord:
    """Assemble a turn from its span and the spans that ran inside it."""
    attributes = turn.attributes or {}
    ordered = sorted(inner, key=_start_time)
    model_calls = tuple(
        _model_call(span) for span in ordered if span.name == _MODEL_SPAN
    )
    tool_calls = tuple(_tool_call(span) for span in ordered if span.name == _TOOL_SPAN)
    trace_id = turn.context.trace_id if turn.context is not None else 0
    usage = TokenUsage(
        input_tokens=attributes.get("harnessed.usage.input_tokens"),
        output_tokens=attributes.get("harnessed.usage.output_tokens"),
        cache_read_tokens=attributes.get("harnessed.usage.cache_read_tokens"),
        reasoning_tokens=attributes.get("harnessed.usage.reasoning_tokens"),
        cost=attributes.get("harnessed.usage.cost"),
    )
    return TurnRecord(
        session_id=attributes.get("session.id"),
        turn_id=attributes.get("harnessed.turn_id"),
        trace_id=format(trace_id, "032x"),
        started_at=_timestamp(turn.start_time),
        duration_ms=_duration_ms(turn),
        outcome=attributes.get("harnessed.outcome"),
        input=_json_attribute(attributes, "input.value"),
        output=_json_attribute(attributes, "output.value"),
        usage=usage,
        model_calls=model_calls,
        tool_calls=tool_calls,
    )


_MODEL_SPAN = "harnessed.model"
_TOOL_SPAN = "harnessed.tool"
_TOOLS_PREFIX = "llm.tools."
_NANOSECONDS_PER_MILLISECOND = 1_000_000
_NANOSECONDS_PER_SECOND = 1_000_000_000


def _model_call(span: ReadableSpan) -> ModelCallRecord:
    attributes = span.attributes or {}
    output_messages = messages_from_attributes(attributes, "llm.output_messages")
    tool_keys = [key for key in attributes if key.startswith(_TOOLS_PREFIX)]
    tool_keys.sort(key=_tool_index)
    usage = TokenUsage(
        input_tokens=attributes.get("llm.token_count.prompt"),
        output_tokens=attributes.get("llm.token_count.completion"),
        cache_read_tokens=attributes.get("llm.token_count.prompt_details.cache_read"),
        reasoning_tokens=attributes.get("llm.token_count.completion_details.reasoning"),
        cost=attributes.get("llm.cost.total"),
    )
    return ModelCallRecord(
        step=attributes.get("harnessed.step"),
        model=attributes.get("llm.model_name"),
        started_at=_timestamp(span.start_time),
        duration_ms=_duration_ms(span),
        status=span.status.status_code.name,
        messages=tuple(messages_from_attributes(attributes, "llm.input_messages")),
        messages_omitted=attributes.get("harnessed.input_messages.omitted", 0),
        response=output_messages[0] if output_messages else None,
        tools=tuple(_tool_name(attributes[key]) for key in tool_keys),
        usage=usage,
    )


def _tool_call(span: ReadableSpan) -> ToolCallRecord:
    attributes = span.attributes or {}
    return ToolCallRecord(
        step=attributes.get("harnessed.step"),
        tool=attributes.get("tool.name"),
        call_id=attributes.get("harnessed.call_id"),
        started_at=_timestamp(span.start_time),
        duration_ms=_duration_ms(span),
        status=attributes.get("harnessed.tool.status"),
        is_error=attributes.get("harnessed.tool.is_error"),
        arguments=_json_attribute(attributes, "input.value"),
        result=_json_attribute(attributes, "output.value"),
    )


def _tool_name(schema: str) -> str | None:
    definition = parse_json_text(schema)
    if isinstance(definition, dict):
        return definition.get("name")
    return None


def _tool_index(key: str) -> int:
    # llm.tools.<index>.tool.json_schema
    index = key.removeprefix(_TOOLS_PREFIX).partition(".")[0]
    return int(index) if index.isdigit() else -1


def _json_attribute(attributes: Mapping[str, Any], key: str) -> Any:
    return parse_json_text(attributes.get(key))


def _start_time(span: ReadableSpan) -> int:
    return span.start_time or 0


def _timestamp(nanoseconds: int | None) -> str:
    seconds = (nanoseconds or 0) / _NANOSECONDS_PER_SECOND
    moment = datetime.fromtimestamp(seconds).astimezone()
    return moment.isoformat(timespec="milliseconds")


def _duration_ms(span: ReadableSpan) -> int | None:
    if span.start_time is None or span.end_time is None:
        return None
    return (span.end_time - span.start_time) // _NANOSECONDS_PER_MILLISECOND

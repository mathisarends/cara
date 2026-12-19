import json
from collections.abc import Mapping
from typing import Annotated, Any

from opentelemetry.util.types import AttributeValue
from pydantic import (
    AliasPath,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    TypeAdapter,
    field_validator,
)


def _parse_json_text(value: Any) -> Any:
    """Parse exported JSON; keep text that a length limit cut off as it is."""
    if not isinstance(value, str):
        return value
    try:
        return json.loads(value)
    except ValueError:
        return value


# A span attribute that holds a JSON document, such as a tool's arguments.
type JsonText = Annotated[Any, BeforeValidator(_parse_json_text)]


def _is_none(value: object) -> bool:
    return value is None


class ContentPart(BaseModel):
    """Text, or an image whose data stays in Phoenix."""

    model_config = ConfigDict(frozen=True)

    type: str
    text: str | None = Field(default=None, exclude_if=_is_none)


class RequestedToolCall(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str | None = None
    name: str | None = Field(
        default=None, validation_alias=AliasPath("function", "name")
    )
    arguments: JsonText = Field(
        default=None, validation_alias=AliasPath("function", "arguments")
    )


class LoggedMessage(BaseModel):
    """A message as the model saw it, with the tool calls it carries.

    A message holds either plain ``content`` or a list of ``parts``, such as
    text beside an image. The log leaves out what a message does not have.
    """

    model_config = ConfigDict(frozen=True)

    role: str
    content: str | None = Field(default=None, exclude_if=_is_none)
    parts: tuple[ContentPart, ...] | None = Field(
        default=None, validation_alias="contents", exclude_if=_is_none
    )
    tool_calls: tuple[RequestedToolCall, ...] | None = Field(
        default=None, exclude_if=_is_none
    )
    tool_call_id: str | None = Field(default=None, exclude_if=_is_none)

    @field_validator("parts", mode="before")
    @classmethod
    def _content_parts(cls, value: Any) -> Any:
        if isinstance(value, dict):
            return _unwrapped(value, "message_content")
        return value

    @field_validator("tool_calls", mode="before")
    @classmethod
    def _requested_calls(cls, value: Any) -> Any:
        if isinstance(value, dict):
            return _unwrapped(value, "tool_call")
        return value


def messages_from_attributes(
    attributes: Mapping[str, AttributeValue], prefix: str
) -> tuple[LoggedMessage, ...]:
    """Rebuild the messages that OpenInference flattened into numbered attributes.

    ``llm.input_messages.0.message.role`` becomes the role of the first message.
    """
    tree: dict[str, Any] = {}
    start = f"{prefix}."
    for key, value in attributes.items():
        if key.startswith(start):
            path = key.removeprefix(start).split(".")
            _insert(tree, path, value)
    messages = _unwrapped(tree, "message")
    return _MESSAGES.validate_python(messages)


_MESSAGES = TypeAdapter(tuple[LoggedMessage, ...])


def _insert(tree: dict[str, Any], path: list[str], value: Any) -> None:
    node = tree
    for part in path[:-1]:
        node = node.setdefault(part, {})
    node[path[-1]] = value


def _unwrapped(numbered: dict[str, Any], wrapper: str) -> list[Any]:
    """The entries of a numbered mapping in order, each taken out of its wrapper."""
    indices = sorted(numbered, key=int)
    return [numbered[index].get(wrapper, {}) for index in indices]

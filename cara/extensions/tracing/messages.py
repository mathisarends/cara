import json
from collections.abc import Mapping
from typing import Annotated, Any

from pydantic import (
    AliasPath,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    TypeAdapter,
    field_validator,
    model_serializer,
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


class ContentPart(BaseModel):
    """Text, or an image whose data stays in Phoenix."""

    model_config = ConfigDict(frozen=True)

    type: str
    text: str | None = None

    @model_serializer(mode="wrap")
    def _omit_unset(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        return _without_none(handler(self))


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
    text beside an image.
    """

    model_config = ConfigDict(frozen=True)

    role: str
    content: str | None = None
    parts: tuple[ContentPart, ...] | None = Field(
        default=None, validation_alias="contents"
    )
    tool_calls: tuple[RequestedToolCall, ...] | None = None
    tool_call_id: str | None = None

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

    @model_serializer(mode="wrap")
    def _omit_unset(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        return _without_none(handler(self))


def messages_from_attributes(
    attributes: Mapping[str, Any], prefix: str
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


def _without_none(fields: dict[str, Any]) -> dict[str, Any]:
    return {name: value for name, value in fields.items() if value is not None}

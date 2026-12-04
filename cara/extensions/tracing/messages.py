import json
from collections.abc import Mapping
from typing import Any

# A message as the model saw it: role, content (text or a list of parts),
# and the tool calls it requested or the call it answers.
type LoggedMessage = dict[str, Any]


def messages_from_attributes(
    attributes: Mapping[str, Any], prefix: str
) -> list[LoggedMessage]:
    """Rebuild the messages that OpenInference flattened into numbered attributes."""
    tree: dict[str, Any] = {}
    start = f"{prefix}."
    for key, value in attributes.items():
        if key.startswith(start):
            path = key.removeprefix(start).split(".")
            _insert(tree, path, value)
    return [_message(entry.get("message", {})) for entry in _ordered(tree)]


def parse_json_text(value: Any) -> Any:
    """Parse exported JSON; keep text that a length limit cut off as it is."""
    if not isinstance(value, str):
        return value
    try:
        return json.loads(value)
    except ValueError:
        return value


def _insert(tree: dict[str, Any], path: list[str], value: Any) -> None:
    node = tree
    for part in path[:-1]:
        node = node.setdefault(part, {})
    node[path[-1]] = value


def _message(node: dict[str, Any]) -> LoggedMessage:
    message: LoggedMessage = {"role": node.get("role")}
    if "content" in node:
        message["content"] = node["content"]
    elif "contents" in node:
        parts = _ordered(node["contents"])
        message["content"] = [_part(part.get("message_content", {})) for part in parts]
    if "tool_calls" in node:
        calls = _ordered(node["tool_calls"])
        message["tool_calls"] = [
            _requested_call(call.get("tool_call", {})) for call in calls
        ]
    if "tool_call_id" in node:
        message["tool_call_id"] = node["tool_call_id"]
    return message


def _ordered(numbered: dict[str, Any]) -> list[dict[str, Any]]:
    return [numbered[index] for index in sorted(numbered, key=int)]


def _part(node: dict[str, Any]) -> dict[str, str]:
    if node.get("type") == "image":
        # The image data itself belongs in Phoenix, not in a line of text.
        return {"type": "image"}
    return {"type": "text", "text": node.get("text", "")}


def _requested_call(node: dict[str, Any]) -> dict[str, Any]:
    function = node.get("function", {})
    return {
        "id": node.get("id"),
        "name": function.get("name"),
        "arguments": parse_json_text(function.get("arguments")),
    }

import json

from harnessed.models import AssistantMessage, ModelRequest, SystemMessage


def request_text(request: ModelRequest) -> str:
    """What the model saw in ``request`` as Markdown: system prompt, tools, conversation."""
    sections: list[str] = []
    conversation: list[str] = []
    for message in request.messages:
        match message:
            case SystemMessage(content=content):
                sections.append(f"# System\n\n{content}")
            case AssistantMessage(tool_calls=tool_calls):
                calls = [
                    f"-> {call.name} {json.dumps(call.arguments, ensure_ascii=False)}"
                    for call in tool_calls
                ]
                lines = [f"## {message.role}", message.text, *calls]
                conversation.append("\n".join(line for line in lines if line))
            case _:
                conversation.append(f"## {message.role}\n{message.text}")
    tools = "\n".join(
        f"- {tool.name}: {_first_line(tool.description)}" for tool in request.tools
    )
    sections.append(f"# Tools ({len(request.tools)})\n\n{tools}")
    sections.append(
        f"# Conversation ({len(conversation)} messages)\n\n" + "\n\n".join(conversation)
    )
    return "\n\n".join(sections) + "\n"


def _first_line(text: str) -> str:
    lines = text.strip().splitlines()
    return lines[0] if lines else ""

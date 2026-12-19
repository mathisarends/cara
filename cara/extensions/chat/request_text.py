import json

from harnessed.models import AssistantMessage, ModelRequest, SystemMessage
from harnessed.models.values import to_dict


def request_text(request: ModelRequest) -> str:
    sections: list[str] = []
    conversation: list[str] = []
    for message in request.messages:
        match message:
            case SystemMessage(content=content):
                sections.append(f"# System\n\n{content}")
            case AssistantMessage(tool_calls=tool_calls):
                calls = []
                for call in tool_calls:
                    arguments = to_dict(call.arguments)
                    calls.append(
                        f"-> {call.name} {json.dumps(arguments, ensure_ascii=False)}"
                    )
                lines = [f"## {message.role}", message.text, *calls]
                conversation.append("\n".join(line for line in lines if line))
            case _:
                conversation.append(f"## {message.role}\n{message.text}")
    searching = request.tool_search is not None
    revealed = set(request.revealed_tools)
    tools = []
    for tool in request.tools:
        deferred = searching and tool.deferred and tool.name not in revealed
        label = " (schema deferred)" if deferred else ""
        tools.append(f"- {tool.name}{label}: {_first_line(tool.description)}")
    sections.append(f"# Tools ({len(tools)})\n\n" + "\n".join(tools))
    sections.append(
        f"# Conversation ({len(conversation)} messages)\n\n" + "\n\n".join(conversation)
    )
    return "\n\n".join(sections) + "\n"


def _first_line(text: str) -> str:
    lines = text.strip().splitlines()
    return lines[0] if lines else ""

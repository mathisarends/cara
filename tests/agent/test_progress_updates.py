import asyncio
from datetime import timedelta
from pathlib import Path

from doubles import ScriptedPrompts, cara_host
from harnessed import Plugin, tool
from harnessed.models import (
    AssistantMessage,
    ModelRequest,
    ModelResponse,
    ModelUsage,
    StopReason,
    ToolCall,
    UserMessage,
)
from harnessed.testing import ScriptedModel, call, reply

from cara import run_channels
from cara.agent import ProgressUpdates
from cara.conversations import ConversationStore


class Research(Plugin):
    @tool(description="Read the sources slowly.", readonly=True)
    async def read_sources(self) -> str:
        await asyncio.sleep(0.3)
        return "Drei Quellen gelesen."

    @tool(description="Compare the sources.", readonly=True)
    def compare_sources(self) -> str:
        return "Die Quellen stimmen überein."


async def test_a_quiet_turn_is_nudged_once_until_the_user_hears_progress(tmp_path):
    progress = ModelResponse(
        AssistantMessage(
            "Ich vergleiche gerade die Quellen.",
            tool_calls=(ToolCall("compare_sources", {}),),
        ),
        ModelUsage(0),
        stop_reason=StopReason.TOOL_CALLS,
    )
    model = ScriptedModel(
        [call(Research.read_sources), progress, reply("Alle Quellen sagen dasselbe.")]
    )

    await _run(model, tmp_path, "Recherchier das bitte gründlich.")

    opening, after_slow_tool, after_progress = model.requests
    assert not _nudges(opening)
    assert len(_nudges(after_slow_tool)) == 1
    assert not _nudges(after_progress)


async def _run(model: ScriptedModel, directory: Path, prompt: str) -> None:
    conversation_store = ConversationStore(directory / "conversations.sqlite3")
    progress_updates = ProgressUpdates(silence=timedelta(seconds=0.2))
    research = Research()
    scripted_prompts = ScriptedPrompts(prompt)
    host = cara_host(
        model,
        plugins=[progress_updates, research],
        host_plugins=[scripted_prompts],
        conversation_store=conversation_store,
    )
    await run_channels(host)


def _nudges(request: ModelRequest) -> list[UserMessage]:
    return [
        message
        for message in request.messages
        if isinstance(message, UserMessage) and message.text.startswith("<nudge>")
    ]

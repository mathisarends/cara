import asyncio
from datetime import timedelta

from doubles import cara_host, user_texts
from harnessed.models import (
    AssistantMessage,
    AssistantTextPart,
    ModelResponse,
    TextPartRef,
    TextPurpose,
)
from harnessed.testing import ScriptedModel, reply

from cara import run_channels
from cara.chat import ChatTerminal, TextChat
from cara.conversations import ConversationStore


async def test_a_scripted_chat_answers_each_message_and_starts_new_conversations(
    tmp_path, capsys
):
    progress = TextPartRef(0, TextPurpose.PROGRESS)
    answer = TextPartRef(1, TextPurpose.ANSWER)
    progress_part = AssistantTextPart("Ich stelle es ein", ref=progress)
    answer_part = AssistantTextPart("Er steht auf dreißig.", ref=answer)
    message = AssistantMessage((progress_part, answer_part))
    response = ModelResponse(message)
    model = ScriptedModel([response, reply("Gern.")])
    terminal = ChatTerminal(("Mach lauter.", "/new", "Danke."), interactive=False)
    conversation_store = ConversationStore(tmp_path / "conversations.sqlite3")
    text_chat = TextChat(
        terminal, request_path=tmp_path / "last-request.md", wait=timedelta(0)
    )
    host = cara_host(
        model, host_plugins=[text_chat], conversation_store=conversation_store
    )

    await asyncio.wait_for(run_channels(host), 10)

    assert user_texts(model.requests[1]) == ["Danke."]
    assert "Ich stelle es ein\nEr steht auf dreißig." in capsys.readouterr().out

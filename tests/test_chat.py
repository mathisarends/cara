import asyncio
from datetime import timedelta

from doubles import cara_host
from harnessed.models import (
    AssistantMessage,
    AssistantTextPart,
    ModelResponse,
    TextPartRef,
    TextPurpose,
    UserMessage,
)
from harnessed.testing import ScriptedModel, reply

from cara import run_channels
from cara.extensions.chat import ChatTerminal, TextChat
from cara.threads import ThreadStore


def test_a_scripted_chat_answers_each_message_and_starts_new_threads(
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
    thread_store = ThreadStore(tmp_path / "threads.sqlite3")
    text_chat = TextChat(
        terminal, request_path=tmp_path / "last-request.md", wait=timedelta(0)
    )
    host = cara_host(model, host_plugins=[text_chat], thread_store=thread_store)

    asyncio.run(asyncio.wait_for(run_channels(host), 10))

    last_turn = [
        m.text for m in model.requests[1].messages if isinstance(m, UserMessage)
    ]
    assert last_turn == ["Danke."]
    assert "Ich stelle es ein\nEr steht auf dreißig." in capsys.readouterr().out

import asyncio
import json
from pathlib import Path

from doubles import ScriptedPrompts
from harnessed.models import AssistantMessage, ModelRequest, ToolMessage, UserMessage
from harnessed.testing import ScriptedModel, call, reply

from cara.agent import CaraAgent
from cara.conversations import (
    ConversationHistory,
    ConversationSettings,
    ConversationStore,
)

ALWAYS_CONTINUE = ConversationSettings(idle_hours=None, day_starts_at=None)
ALWAYS_NEW = ConversationSettings(idle_hours=1e-9, day_starts_at=None)


def test_conversation_continues_after_restart(tmp_path):
    first = ScriptedModel([reply("Notiert: Lasagne.")])
    returning = ScriptedModel([reply("Lasagne.")])

    _run(first, tmp_path, ALWAYS_CONTINUE, "Heute Abend gibt es Lasagne.")
    _run(returning, tmp_path, ALWAYS_CONTINUE, "Was gibt es heute Abend?")

    assert _dialogue(returning.requests[0]) == [
        "Heute Abend gibt es Lasagne.",
        "Notiert: Lasagne.",
        "Was gibt es heute Abend?",
    ]


def test_a_conversation_over_by_the_settings_starts_without_history(tmp_path):
    first = ScriptedModel([reply("Notiert: Lasagne.")])
    returning = ScriptedModel([reply("Das weiss ich nicht.")])

    _run(first, tmp_path, ALWAYS_NEW, "Heute Abend gibt es Lasagne.")
    _run(returning, tmp_path, ALWAYS_NEW, "Was gibt es heute Abend?")

    assert _dialogue(returning.requests[0]) == ["Was gibt es heute Abend?"]


def test_new_conversation_takes_effect_with_the_next_turn(tmp_path):
    model = ScriptedModel(
        [
            reply("Gerne."),
            call(ConversationHistory.new_conversation),
            reply("Okay, neues Thema."),
            reply("Sonnig."),
        ]
    )

    _run(
        model,
        tmp_path,
        ALWAYS_CONTINUE,
        "Wir planen den Urlaub.",
        "Lass uns ueber etwas anderes reden.",
        "Wie wird das Wetter?",
    )

    tool_turn = model.requests[2]
    assert _dialogue(tool_turn)[0] == "Wir planen den Urlaub."
    assert _dialogue(model.requests[-1]) == ["Wie wird das Wetter?"]


def test_search_finds_compound_words_in_earlier_conversations(tmp_path):
    first = ScriptedModel([reply("Ich merke es mir.")])
    _run(first, tmp_path, ALWAYS_NEW, "Die Schreibtischlampe flackert seit gestern.")
    searching = ScriptedModel(
        [
            call(ConversationHistory.search_conversations, query="Lampe flackern"),
            reply("Die Schreibtischlampe flackert."),
        ]
    )
    _run(searching, tmp_path, ALWAYS_NEW, "Was war mit der Lampe?")

    (result,) = _tool_results(searching.requests[-1])
    matches = {match["text"]: match for match in json.loads(result.text)}
    match = matches["Die Schreibtischlampe flackert seit gestern."]
    assert match["role"] == "user"

    first_id = match["conversation_id"]
    reading = ScriptedModel(
        [
            call(ConversationHistory.read_conversation, conversation_id=first_id),
            call(ConversationHistory.read_conversation, conversation_id="unknown"),
            reply("Erledigt."),
        ]
    )
    _run(reading, tmp_path, ALWAYS_NEW, "Lies das alte Gespraech.")

    transcript, missing = _tool_results(reading.requests[-1])
    messages = json.loads(transcript.text)["messages"]
    assert [message["text"] for message in messages] == [
        "Die Schreibtischlampe flackert seit gestern.",
        "Ich merke es mir.",
    ]
    assert missing.is_error


def _run(
    model: ScriptedModel,
    directory: Path,
    settings: ConversationSettings,
    *prompts: str,
) -> None:
    conversation_store = ConversationStore(directory / "conversations.sqlite3")
    conversation_history = ConversationHistory(conversation_store)
    scripted_prompts = ScriptedPrompts(*prompts)
    agent = CaraAgent(
        model,
        plugins=[conversation_history],
        runtime_plugins=[scripted_prompts],
        conversation_store=conversation_store,
        conversation_settings=settings,
    )
    asyncio.run(agent.run())


def _dialogue(request: ModelRequest) -> list[str]:
    return [
        message.text
        for message in request.messages
        if isinstance(message, UserMessage | AssistantMessage) and message.text
    ]


def _tool_results(request: ModelRequest) -> list[ToolMessage]:
    return [message for message in request.messages if isinstance(message, ToolMessage)]

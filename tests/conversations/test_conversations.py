import asyncio
import json
import sqlite3
from contextlib import AsyncExitStack, aclosing, closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

from doubles import ScriptedPrompts, cara_host, is_conversation_notice
from harnessed import Agent
from harnessed.events import TextDeltaEvent
from harnessed.models import (
    AssistantMessage,
    InputOrigin,
    ModelRequest,
    ToolMessage,
    UserMessage,
)
from harnessed.testing import ScriptedModel, call, reply

from cara import Conversation, run_channels
from cara.conversations import (
    ConversationHistory,
    ConversationSettings,
    ConversationStore,
    Exchange,
    RecentDialogue,
)

DEFAULTS = ConversationSettings()
ALWAYS_NEW = ConversationSettings(context_timeout_minutes=1e-9)


async def test_restart_passes_only_recent_exchanges_into_a_fresh_conversation(tmp_path):
    settings = ConversationSettings(max_recent_exchanges=1)
    first = ScriptedModel([reply("OK"), reply("Notiert: Lasagne.")])
    returning = ScriptedModel([reply("Lasagne.")])

    await _run(first, tmp_path, settings, "Licht an.", "Heute Abend gibt es Lasagne.")
    await _run(returning, tmp_path, settings, "Was gibt es heute Abend?")

    (notice,) = _conversation_notices(returning.requests[0])
    assert "Heute Abend gibt es Lasagne." in notice
    assert "Notiert: Lasagne." in notice
    assert "Licht an." not in notice
    assert _dialogue(returning.requests[0]) == ["Was gibt es heute Abend?"]
    async with ConversationStore(tmp_path / "conversations.sqlite3") as store:
        archive = await store.recent_conversations(5)
        assert [item.message_count for item in archive] == [2, 4]
        assert len(await store.search("Lasagne", limit=10)) == 3


async def test_reminders_cannot_extend_dialogue_and_four_am_does_not_clear_it(tmp_path):
    start = datetime(2026, 12, 31, 3, 59, tzinfo=UTC)
    async with ConversationStore(tmp_path / "conversations.sqlite3") as store:
        recent = RecentDialogue(store, DEFAULTS)
        session_id = await store.start_conversation()
        question = Exchange("Flights?", "Barcelona.", "office", start)
        await recent.record(session_id, question)
        later = start + timedelta(minutes=4)
        await recent.record(session_id, Exchange("", "Tea is ready.", "kitchen", later))

        assert await recent.snapshot(later) == (question,)
        assert await recent.snapshot(start + timedelta(minutes=5)) == ()
        assert len(await store.search("Barcelona", limit=1)) == 1


async def test_upgrading_keeps_old_room_history_searchable_but_out_of_context(tmp_path):
    path = tmp_path / "conversations.sqlite3"
    with closing(sqlite3.connect(path)) as database:
        database.executescript("""
            CREATE TABLE threads (session_id TEXT PRIMARY KEY, scope TEXT,
                started_at REAL NOT NULL, last_active_at REAL NOT NULL);
            INSERT INTO threads VALUES ('old', 'room:kitchen', 1700000000, 1700000001);
            CREATE TABLE messages (id INTEGER PRIMARY KEY, session_id TEXT,
                position INTEGER, role TEXT, text TEXT, created_at REAL);
            INSERT INTO messages VALUES (1, 'old', 0, 'user', 'Old request', 1700000001);
            CREATE VIRTUAL TABLE messages_fts USING fts5(
                text, content='messages', content_rowid='id',
                tokenize='trigram remove_diacritics 1');
            INSERT INTO messages_fts(messages_fts) VALUES ('rebuild');
        """)

    async with ConversationStore(path) as store:
        (match,) = await store.search("request", limit=5)
        assert match.conversation_id == "old"
        assert await store.recent_dialogue(5) == ()


async def test_a_conversation_left_paused_by_a_crash_answers_after_a_restart(tmp_path):
    model = ScriptedModel([reply("Hallo!")])

    agent = Agent(model=model)
    store = ConversationStore(tmp_path / "conversations.sqlite3")
    async with asyncio.timeout(5), store, AsyncExitStack() as resources:
        conversation_id = await store.start_conversation()
        async with agent.session(id=conversation_id, store=store) as session:
            await session.pause()
            await session.submit("Old command that was never confirmed.")
        conversation = Conversation(agent, store, DEFAULTS)
        resources.push_async_callback(conversation.close)
        answer = await conversation.start("Hallo")
        async with aclosing(answer) as stream:
            spoken = [
                event.text
                async for event in stream
                if isinstance(event, TextDeltaEvent)
            ]

    assert spoken == ["Hallo!"]
    (request,) = model.requests
    assert _dialogue(request) == ["Hallo"]


async def test_a_conversation_over_by_the_settings_starts_without_history(tmp_path):
    first = ScriptedModel([reply("Notiert: Lasagne.")])
    returning = ScriptedModel([reply("Das weiss ich nicht.")])

    await _run(first, tmp_path, ALWAYS_NEW, "Heute Abend gibt es Lasagne.")
    await _run(returning, tmp_path, ALWAYS_NEW, "Was gibt es heute Abend?")

    assert "Lasagne" not in _conversation_notices(returning.requests[0])[0]
    assert _dialogue(returning.requests[0]) == ["Was gibt es heute Abend?"]


async def test_an_automatic_prompt_stays_in_context_without_becoming_user_history(
    tmp_path,
):
    model = ScriptedModel([reply("Der Tee ist fertig."), reply("Gern.")])
    agent = Agent(model=model)
    async with ConversationStore(tmp_path / "conversations.sqlite3") as store:
        conversation = Conversation(agent, store)
        for text, origin in [
            ("Tea timer expired.", InputOrigin.APPLICATION),
            ("Danke.", InputOrigin.USER),
        ]:
            answer = await conversation.start(text, origin=origin)
            async with aclosing(answer) as stream:
                async for _ in stream:
                    pass
        await conversation.close()
        (saved,) = await store.recent_conversations(1)
        messages = await store.messages(saved.conversation_id, offset=0, limit=10)
        (exchange,) = await store.recent_dialogue(5)
        assert exchange.user == "Danke."
    assert "Tea timer expired." in _dialogue(model.requests[-1])
    assert [m.text for m in messages] == ["Der Tee ist fertig.", "Danke.", "Gern."]


async def test_context_reset_takes_effect_with_the_next_turn(tmp_path):
    model = ScriptedModel(
        [
            reply("Gerne."),
            call(ConversationHistory.reset_context),
            reply("Okay, neues Thema."),
            reply("Sonnig."),
        ]
    )

    await _run(
        model,
        tmp_path,
        DEFAULTS,
        "Wir planen den Urlaub.",
        "Fang bitte von vorne an.",
        "Wie wird das Wetter?",
    )

    tool_turn = model.requests[2]
    assert _dialogue(tool_turn)[0] == "Wir planen den Urlaub."
    assert _dialogue(model.requests[-1]) == ["Wie wird das Wetter?"]
    assert "Urlaub" not in _conversation_notices(model.requests[-1])[0]


async def test_search_finds_compound_words_in_earlier_conversations(tmp_path):
    first = ScriptedModel([reply("Ich merke es mir.")])
    await _run(
        first, tmp_path, ALWAYS_NEW, "Die Schreibtischlampe flackert seit gestern."
    )
    searching = ScriptedModel(
        [
            call(ConversationHistory.search_conversations, query="Lampe flackern"),
            reply("Die Schreibtischlampe flackert."),
        ]
    )
    await _run(searching, tmp_path, ALWAYS_NEW, "Was war mit der Lampe?")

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
    await _run(reading, tmp_path, ALWAYS_NEW, "Lies das alte Gespraech.")

    transcript, missing = _tool_results(reading.requests[-1])
    messages = json.loads(transcript.text)["messages"]
    assert [message["text"] for message in messages] == [
        "Die Schreibtischlampe flackert seit gestern.",
        "Ich merke es mir.",
    ]
    assert missing.is_error


async def _run(
    model: ScriptedModel,
    directory: Path,
    settings: ConversationSettings,
    *prompts: str,
) -> None:
    conversation_store = ConversationStore(directory / "conversations.sqlite3")
    conversation_history = ConversationHistory()
    scripted_prompts = ScriptedPrompts(*prompts)
    host = cara_host(
        model,
        plugins=[conversation_history],
        host_plugins=[scripted_prompts],
        conversation_store=conversation_store,
        conversation_settings=settings,
    )
    await run_channels(host)


def _dialogue(request: ModelRequest) -> list[str]:
    return [
        message.text
        for message in request.messages
        if isinstance(message, UserMessage | AssistantMessage)
        and message.text
        and not is_conversation_notice(message)
    ]


def _conversation_notices(request: ModelRequest) -> list[str]:
    return [
        message.text for message in request.messages if is_conversation_notice(message)
    ]


def _tool_results(request: ModelRequest) -> list[ToolMessage]:
    return [message for message in request.messages if isinstance(message, ToolMessage)]

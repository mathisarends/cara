import asyncio
import json
from contextlib import AsyncExitStack, aclosing
from pathlib import Path

from doubles import ScriptedPrompts, cara_host, is_conversation_notice
from harnessed import Agent
from harnessed.events import TextDeltaEvent
from harnessed.models import AssistantMessage, ModelRequest, ToolMessage, UserMessage
from harnessed.testing import ScriptedModel, call, reply

from cara import LiveThread, run_channels
from cara.threads import ThreadHistory, ThreadSettings, ThreadStore

ALWAYS_CONTINUE = ThreadSettings(idle_hours=None, day_starts_at=None)
ALWAYS_NEW = ThreadSettings(idle_hours=1e-9, day_starts_at=None)


async def test_thread_continues_after_restart(tmp_path):
    first = ScriptedModel([reply("Notiert: Lasagne.")])
    returning = ScriptedModel([reply("Lasagne.")])

    await _run(first, tmp_path, ALWAYS_CONTINUE, "Heute Abend gibt es Lasagne.")
    await _run(returning, tmp_path, ALWAYS_CONTINUE, "Was gibt es heute Abend?")

    assert _dialogue(returning.requests[0]) == [
        "Heute Abend gibt es Lasagne.",
        "Notiert: Lasagne.",
        "Was gibt es heute Abend?",
    ]


async def test_a_continued_thread_learns_how_long_ago_the_last_conversation_ended(
    tmp_path,
):
    first = ScriptedModel([reply("Notiert: Lasagne.")])
    returning = ScriptedModel([reply("Lasagne.")])

    await _run(first, tmp_path, ALWAYS_CONTINUE, "Heute Abend gibt es Lasagne.")
    await _run(returning, tmp_path, ALWAYS_CONTINUE, "Was gibt es heute Abend?")

    (began,) = _conversation_notices(first.requests[0])
    assert "ended" not in began
    (_, resumed) = _conversation_notices(returning.requests[0])
    assert "The previous one in this thread ended less than a minute ago" in resumed


async def test_a_thread_left_paused_by_a_crash_answers_after_a_restart(tmp_path):
    model = ScriptedModel([reply("Hallo!")])

    agent = Agent(model=model)
    store = ThreadStore(tmp_path / "threads.sqlite3")
    async with asyncio.timeout(5), store, AsyncExitStack() as resources:
        thread_id = await store.start_thread()
        async with agent.session(id=thread_id, store=store) as session:
            await session.pause()
            await session.submit("Old command that was never confirmed.")
        live_thread = LiveThread(agent, store, ALWAYS_CONTINUE)
        resources.push_async_callback(live_thread.close)
        answer = await live_thread.start("Hallo")
        async with aclosing(answer) as stream:
            spoken = [
                event.text
                async for event in stream
                if isinstance(event, TextDeltaEvent)
            ]

    assert spoken == ["Hallo!"]
    (request,) = model.requests
    assert _dialogue(request) == ["Hallo"]


async def test_a_thread_over_by_the_settings_starts_without_history(tmp_path):
    first = ScriptedModel([reply("Notiert: Lasagne.")])
    returning = ScriptedModel([reply("Das weiss ich nicht.")])

    await _run(first, tmp_path, ALWAYS_NEW, "Heute Abend gibt es Lasagne.")
    await _run(returning, tmp_path, ALWAYS_NEW, "Was gibt es heute Abend?")

    assert _dialogue(returning.requests[0]) == ["Was gibt es heute Abend?"]


async def test_an_automatic_prompt_stays_in_context_without_becoming_user_history(
    tmp_path,
):
    model = ScriptedModel([reply("Der Tee ist fertig."), reply("Gern.")])
    agent = Agent(model=model)
    async with ThreadStore(tmp_path / "threads.sqlite3") as store:
        thread_id = await store.start_thread()
        async with agent.session(id=thread_id, store=store) as session:
            reminder = UserMessage("Tea timer expired.")
            await session.run(reminder)
            await session.run("Danke.")
        messages = await store.messages(thread_id, offset=0, limit=10)
    assert "Tea timer expired." in _dialogue(model.requests[-1])
    assert [m.text for m in messages] == ["Der Tee ist fertig.", "Danke.", "Gern."]


async def test_new_thread_takes_effect_with_the_next_turn(tmp_path):
    model = ScriptedModel(
        [
            reply("Gerne."),
            call(ThreadHistory.new_thread),
            reply("Okay, neues Thema."),
            reply("Sonnig."),
        ]
    )

    await _run(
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


async def test_search_finds_compound_words_in_earlier_threads(tmp_path):
    first = ScriptedModel([reply("Ich merke es mir.")])
    await _run(
        first, tmp_path, ALWAYS_NEW, "Die Schreibtischlampe flackert seit gestern."
    )
    searching = ScriptedModel(
        [
            call(ThreadHistory.search_threads, query="Lampe flackern"),
            reply("Die Schreibtischlampe flackert."),
        ]
    )
    await _run(searching, tmp_path, ALWAYS_NEW, "Was war mit der Lampe?")

    (result,) = _tool_results(searching.requests[-1])
    matches = {match["text"]: match for match in json.loads(result.text)}
    match = matches["Die Schreibtischlampe flackert seit gestern."]
    assert match["role"] == "user"

    first_id = match["thread_id"]
    reading = ScriptedModel(
        [
            call(ThreadHistory.read_thread, thread_id=first_id),
            call(ThreadHistory.read_thread, thread_id="unknown"),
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
    settings: ThreadSettings,
    *prompts: str,
) -> None:
    thread_store = ThreadStore(directory / "threads.sqlite3")
    thread_history = ThreadHistory()
    scripted_prompts = ScriptedPrompts(*prompts)
    host = cara_host(
        model,
        plugins=[thread_history],
        host_plugins=[scripted_prompts],
        thread_store=thread_store,
        thread_settings=settings,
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

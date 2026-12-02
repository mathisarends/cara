import asyncio

from doubles import ScriptedPrompts
from harnessed.models import AssistantMessage, UserMessage
from harnessed.testing import ScriptedModel, reply

from cara.agent import CaraAgent
from cara.conversations import ConversationStore


def test_conversation_continues_after_restart(tmp_path):
    store_path = tmp_path / "conversations.sqlite3"
    first = ScriptedModel([reply("Notiert: Lasagne.")])
    returning = ScriptedModel([reply("Lasagne.")])
    for model, prompt in [
        (first, "Heute Abend gibt es Lasagne."),
        (returning, "Was gibt es heute Abend?"),
    ]:
        prompts = ScriptedPrompts(prompt)
        store = ConversationStore(store_path)
        agent = CaraAgent(model, runtime_plugins=[prompts], conversation_store=store)
        asyncio.run(agent.run())

    history = [
        message.text
        for message in returning.requests[0].messages
        if isinstance(message, UserMessage | AssistantMessage)
    ]
    assert history == [
        "Heute Abend gibt es Lasagne.",
        "Notiert: Lasagne.",
        "Was gibt es heute Abend?",
    ]

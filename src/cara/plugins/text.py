import asyncio

from harnessed import events
from harnessed.kernel import PluginBase, hook, needs

from cara.agent import AgentStarted, Conversation


class Terminal(PluginBase):
    _conversation = needs(Conversation)

    @hook(AgentStarted)
    async def _chat(self, event: AgentStarted) -> None:
        while True:
            try:
                prompt = await asyncio.to_thread(input, "> ")
            except EOFError:
                return
            if prompt.strip() == "/exit":
                return
            if not prompt.strip():
                continue
            async with self._conversation.stream(prompt) as stream:
                async for update in stream:
                    if isinstance(update, events.TextDeltaEvent):
                        print(update.text, end="", flush=True)
            print()

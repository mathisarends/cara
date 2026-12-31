from datetime import timedelta
from pathlib import Path

from harnessed import Plugin, hook, needs

from cara.agent import AgentStarted, Conversation, ProactivePrompts

from .conversation import ChatConversation
from .terminal import ChatTerminal


class TextChat(Plugin):
    _conversation = needs(Conversation)
    _proactive_prompts = needs(ProactivePrompts)

    def __init__(
        self, terminal: ChatTerminal, *, request_path: Path, wait: timedelta
    ) -> None:
        super().__init__()
        self._terminal = terminal
        self._request_path = request_path
        self._wait = wait

    @hook(AgentStarted)
    async def _converse(self, _event: AgentStarted) -> None:
        conversation = ChatConversation(
            self._conversation,
            self._terminal,
            request_path=self._request_path,
            wait=self._wait,
        )
        await conversation.run(self._proactive_prompts)

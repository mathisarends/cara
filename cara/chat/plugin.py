from datetime import timedelta
from pathlib import Path

from harnessed import Plugin, hook, needs

from cara.agent import AgentStarted, LiveThread, ProactivePrompts
from cara.threads import ThreadStore

from .conversation import ChatConversation
from .terminal import ChatTerminal


class TextChat(Plugin):
    _live_thread = needs(LiveThread)
    _proactive_prompts = needs(ProactivePrompts)
    _thread_store = needs(ThreadStore)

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
            self._live_thread,
            self._terminal,
            self._thread_store,
            request_path=self._request_path,
            wait=self._wait,
        )
        await conversation.run(self._proactive_prompts)

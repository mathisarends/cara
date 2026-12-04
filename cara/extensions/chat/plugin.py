import json
from collections.abc import Iterable
from datetime import timedelta
from pathlib import Path

from harnessed import Plugin, hook, needs, observes
from harnessed.hooks import ExecuteTool, Next
from harnessed.models import ToolCall, ToolResult
from harnessed.tools import ToolSelector

from cara.agent import AgentStarted, LiveThread, ProactivePrompts
from cara.threads import ThreadStore
from cara.voice import ACKNOWLEDGE

from .conversation import ChatConversation
from .options import EffectPolicy
from .terminal import ChatTerminal

_DENIED = (
    "Not run: in this test chat, tools that act on the real home are switched "
    "off. Tell the user briefly what you would have done."
)


class TextChat(Plugin):
    """Talk with Cara in the terminal: typed turns on the live thread instead of voice.

    Once the agent has started, the chat runs until its input ends; then the
    agent shuts down.
    """

    _live_thread = needs(LiveThread)
    _proactive_prompts = needs(ProactivePrompts)
    _acknowledge = observes(ACKNOWLEDGE)

    def __init__(
        self,
        terminal: ChatTerminal,
        thread_store: ThreadStore,
        *,
        request_path: Path,
        wait: timedelta,
    ) -> None:
        super().__init__()
        self._terminal = terminal
        self._thread_store = thread_store
        self._request_path = request_path
        self._wait = wait

    @hook(AgentStarted)
    async def _converse(self, event: AgentStarted) -> None:
        conversation = ChatConversation(
            self._live_thread,
            self._terminal,
            self._thread_store,
            acknowledge=self._acknowledge,
            request_path=self._request_path,
            wait=self._wait,
        )
        await conversation.run(self._proactive_prompts)


class EffectGate(Plugin):
    """Hold back the tools that act on the real home, as the chat's policy says.

    ``effects`` selects those tools, such as the shell or the camera. With
    ``EffectPolicy.ASK`` the person at ``terminal`` decides each call.
    """

    def __init__(
        self,
        effects: Iterable[ToolSelector],
        policy: EffectPolicy,
        terminal: ChatTerminal,
    ) -> None:
        super().__init__()
        self._effects = tuple(effects)
        self._policy = policy
        self._terminal = terminal

    @hook(ExecuteTool)
    async def _gate(self, event: ExecuteTool, next_: Next[ToolResult]) -> ToolResult:
        if not any(event.matches(effect) for effect in self._effects):
            return await next_()
        match self._policy:
            case EffectPolicy.ALLOW:
                return await next_()
            case EffectPolicy.ASK:
                question = f"Run {_described(event.call)} for real?"
                if await self._terminal.confirm(question):
                    return await next_()
                return ToolResult.denied(_DENIED)
            case EffectPolicy.DENY:
                return ToolResult.denied(_DENIED)


def _described(call: ToolCall) -> str:
    argv = call.arguments.get("argv")
    if isinstance(argv, list):
        return " ".join(str(argument) for argument in argv)
    arguments = json.dumps(call.arguments, ensure_ascii=False)
    return f"{call.name} {arguments}"

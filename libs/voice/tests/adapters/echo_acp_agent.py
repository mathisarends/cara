"""ACP peer for exercising speech turn boundaries over real stdio."""

import asyncio

from acp import PROTOCOL_VERSION, Agent, run_agent
from acp.interfaces import Client
from acp.schema import (
    AgentMessageChunk,
    AgentThoughtChunk,
    InitializeResponse,
    NewSessionResponse,
    PromptResponse,
    TextContentBlock,
)


class EchoAgent(Agent):
    def __init__(self) -> None:
        self._sessions = 0
        self._cancel = asyncio.Event()

    def on_connect(self, conn: Client) -> None:
        self._voice_client = conn

    async def initialize(self, **kwargs: object) -> InitializeResponse:
        return InitializeResponse(protocol_version=PROTOCOL_VERSION)

    async def new_session(self, **kwargs: object) -> NewSessionResponse:
        self._sessions += 1
        return NewSessionResponse(session_id=str(self._sessions))

    async def prompt(
        self, prompt: list[TextContentBlock], session_id: str, **kwargs: object
    ) -> PromptResponse:
        self._cancel.clear()
        thought = TextContentBlock(text="This is private.")
        update = AgentThoughtChunk(content=thought)
        await self._voice_client.session_update(session_id=session_id, update=update)
        for text in ("Sitzung ", session_id, ". ", prompt[0].text):
            content = TextContentBlock(text=text)
            message = AgentMessageChunk(content=content)
            await self._voice_client.session_update(
                session_id=session_id, update=message
            )
        if prompt[0].text == "pause":
            await self._cancel.wait()
            return PromptResponse(stop_reason="cancelled")
        return PromptResponse(stop_reason="end_turn")

    async def cancel(self, **kwargs: object) -> None:
        self._cancel.set()


if __name__ == "__main__":
    agent = EchoAgent()
    asyncio.run(run_agent(agent))

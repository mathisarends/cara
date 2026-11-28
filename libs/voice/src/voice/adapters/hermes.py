import asyncio
import logging
import os
import re
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Self, cast

from acp import PROTOCOL_VERSION, Agent, Client, RequestError, spawn_agent_process
from acp.schema import (
    AgentMessageChunk,
    DeniedOutcome,
    PermissionOption,
    PromptResponse,
    RequestPermissionResponse,
    TextContentBlock,
    ToolCallUpdate,
)

from voice.config import HermesConfig

logger = logging.getLogger(__name__)


class _SpeechClient:
    def __init__(self) -> None:
        self._session_id: str | None = None
        self._text: asyncio.Queue[str | None] | None = None

    def listen(self, session_id: str, text: asyncio.Queue[str | None]) -> None:
        self._session_id = session_id
        self._text = text

    def detach(self) -> None:
        self._text = None

    async def session_update(
        self, session_id: str, update: object, **kwargs: object
    ) -> None:
        if session_id != self._session_id or self._text is None:
            return
        if isinstance(update, AgentMessageChunk) and isinstance(
            update.content, TextContentBlock
        ):
            self._text.put_nowait(update.content.text)

    async def request_permission(
        self,
        session_id: str,
        tool_call: ToolCallUpdate,
        options: list[PermissionOption],
        **kwargs: object,
    ) -> RequestPermissionResponse:
        logger.warning("Hermes requested tool approval during a voice turn")
        outcome = DeniedOutcome()
        return RequestPermissionResponse(outcome=outcome)


class HermesConversation:
    def __init__(
        self, agent_connection: Agent, speech_client: _SpeechClient, cwd: str
    ) -> None:
        self._agent_connection = agent_connection
        self._speech_client = speech_client
        self._cwd = cwd
        self._session_id: str | None = None

    @classmethod
    async def connect(cls, settings: HermesConfig, resources: AsyncExitStack) -> Self:
        speech_client = _SpeechClient()
        command, *args = settings.command
        agent_process = spawn_agent_process(
            # The SDK routes missing optional methods to "method not found".
            # This client advertises no file, terminal or MCP capabilities.
            cast(Client, speech_client),
            command,
            *args,
            env=os.environ,
            transport_kwargs={"stderr": None},
        )
        agent_connection, _ = await resources.enter_async_context(agent_process)
        async with asyncio.timeout(30):
            initialized = await agent_connection.initialize(
                protocol_version=PROTOCOL_VERSION
            )
        if initialized.protocol_version != PROTOCOL_VERSION:
            raise ConnectionError(
                f"Unsupported ACP version {initialized.protocol_version}"
            )
        return cls(agent_connection, speech_client, settings.cwd)

    def end_conversation(self) -> None:
        self._session_id = None

    @asynccontextmanager
    async def reply(self, transcript: str) -> AsyncGenerator[AsyncIterator[str]]:
        if self._session_id is None:
            async with asyncio.timeout(30):
                session = await self._agent_connection.new_session(
                    cwd=self._cwd, mcp_servers=[]
                )
            self._session_id = session.session_id
        session_id = self._session_id
        chunks: asyncio.Queue[str | None] = asyncio.Queue()
        self._speech_client.listen(session_id, chunks)
        message = TextContentBlock(text=transcript)
        prompt = asyncio.create_task(
            self._agent_connection.prompt(session_id=session_id, prompt=[message])
        )
        prompt.add_done_callback(lambda _: chunks.put_nowait(None))
        try:
            yield _phrases(chunks, prompt)
        finally:
            self._speech_client.detach()
            if not prompt.done():
                # ACP updates carry a session ID. Drain the old prompt before
                # reusing that ID so late updates cannot reach the next reply.
                try:
                    async with asyncio.timeout(1):
                        await self._agent_connection.cancel(session_id=session_id)
                        await asyncio.shield(prompt)
                except (TimeoutError, OSError, RequestError) as error:
                    logger.warning("Lost ACP cancellation acknowledgement: %s", error)
                    self.end_conversation()
            prompt.cancel()
            await asyncio.gather(prompt, return_exceptions=True)


async def _phrases(
    chunks: asyncio.Queue[str | None], prompt: asyncio.Task[PromptResponse]
) -> AsyncIterator[str]:
    buffer = ""
    first_phrase = True
    deadline: float | None = None
    loop = asyncio.get_running_loop()
    while True:
        try:
            async with asyncio.timeout_at(deadline):
                chunk = await chunks.get()
        except TimeoutError:
            # A paused token stream may end mid-word. Emit only complete words.
            boundary = max(buffer.rfind(" "), buffer.rfind("\n")) + 1
            if boundary and buffer[:boundary].strip():
                yield buffer[:boundary]
                buffer = buffer[boundary:]
                first_phrase = False
            deadline = None
            continue
        if chunk is None:
            result = prompt.result()
            if result.stop_reason != "end_turn":
                raise RuntimeError(f"Hermes stopped the prompt: {result.stop_reason}")
            if buffer.strip():
                yield buffer
            return
        buffer += chunk
        while buffer:
            boundary = _phrase_boundary(buffer, first_phrase)
            if not boundary:
                break
            phrase, buffer = buffer[:boundary], buffer[boundary:]
            if phrase.strip():
                yield phrase
                first_phrase = False
            deadline = None
        if buffer.strip() and deadline is None:
            deadline = loop.time() + (0.25 if first_phrase else 2.0)


_PUNCTUATION = re.compile(r"[.!?;:,\n](?:\s|$)")


def _phrase_boundary(text: str, first_phrase: bool) -> int:
    # After the first audio, larger phrases preserve prosody and conserve
    # Deepgram's per-connection flush budget.
    minimum, maximum = (0, 56) if first_phrase else (80, 220)
    punctuation = _PUNCTUATION.search(text, minimum, maximum)
    if punctuation:
        return punctuation.end()
    if len(text) < maximum:
        return 0
    return text.rfind(" ", 0, maximum) + 1 or maximum

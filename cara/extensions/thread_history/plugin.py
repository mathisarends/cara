from dataclasses import dataclass
from datetime import datetime
from typing import Annotated

from harnessed import Plugin, SystemPrompt, tool
from harnessed.tools import ToolError
from pydantic import Field

from cara.situation.rooms import VOICE_ORIGIN
from cara.threads.store import (
    StoredMessage,
    StoredThread,
    ThreadStore,
)

_INSTRUCTIONS = (
    "Your conversations are stored as threads. When the user refers to something "
    "said before that is not in this thread, find it with search_threads and "
    "read the surrounding messages with read_thread. Use list_threads for "
    "questions such as what you talked about yesterday. Call new_thread when the "
    "user wants to start over or moves to an unrelated topic. The memory files "
    "hold lasting facts; threads hold the details."
)


@dataclass(frozen=True, slots=True)
class ThreadTranscript:
    thread_id: str
    started_at: datetime
    message_count: int
    offset: int
    messages: tuple[StoredMessage, ...]


class ThreadHistory(Plugin):
    """Let Cara start a new thread and search or reread earlier ones."""

    def __init__(self, thread_store: ThreadStore) -> None:
        super().__init__()
        self._thread_store = thread_store

    def instructions(self) -> SystemPrompt:
        return SystemPrompt(_INSTRUCTIONS)

    @tool
    async def new_thread(self) -> str:
        """Start a new thread with the next user turn, without this history."""
        origin = VOICE_ORIGIN.get()
        scope = origin.thread_scope if origin is not None else None
        await self._thread_store.start_thread(scope=scope)
        return (
            "The next turn starts a new thread. This one stays stored and searchable."
        )

    @tool(readonly=True)
    async def search_threads(
        self, query: str, limit: Annotated[int, Field(ge=1, le=20)] = 8
    ) -> list[StoredMessage]:
        """Find messages from all threads that contain the query's words.

        Results are ranked by relevance. Words match inside compound words.
        """
        return await self._thread_store.search(query, limit=limit)

    @tool(readonly=True)
    async def list_threads(
        self, limit: Annotated[int, Field(ge=1, le=30)] = 10
    ) -> list[StoredThread]:
        """List threads, most recently active first, with their opening message."""
        return await self._thread_store.recent_threads(limit)

    @tool(readonly=True)
    async def read_thread(
        self,
        thread_id: str,
        offset: Annotated[int, Field(ge=0)] = 0,
        limit: Annotated[int, Field(ge=1, le=50)] = 20,
    ) -> ThreadTranscript:
        """Read a thread's messages in order, starting at offset."""
        thread = await self._thread_store.thread(thread_id)
        if thread is None:
            raise ToolError(f"No thread has the ID {thread_id}")
        messages = await self._thread_store.messages(
            thread_id, offset=offset, limit=limit
        )
        return ThreadTranscript(
            thread_id=thread_id,
            started_at=thread.started_at,
            message_count=thread.message_count,
            offset=offset,
            messages=tuple(messages),
        )

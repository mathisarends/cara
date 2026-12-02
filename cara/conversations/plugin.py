from dataclasses import dataclass
from datetime import datetime
from typing import Annotated

from harnessed import Plugin, SystemPrompt, tool
from harnessed.tools import ToolError
from pydantic import Field

from cara.conversations.store import (
    ConversationStore,
    StoredConversation,
    StoredMessage,
)

_INSTRUCTIONS = (
    "Earlier conversations are stored and searchable. When the user refers to "
    "something said before that is not in this conversation, find it with "
    "search_conversations and read the surrounding messages with "
    "read_conversation. Use list_conversations for questions such as what you "
    "talked about yesterday. Call new_conversation when the user wants to start "
    "over or moves to an unrelated topic. The memory files hold lasting facts; "
    "stored conversations hold the details."
)


@dataclass(frozen=True, slots=True)
class ConversationTranscript:
    conversation_id: str
    started_at: datetime
    message_count: int
    offset: int
    messages: list[StoredMessage]


class ConversationHistory(Plugin):
    """Let Cara start a new conversation and search or reread earlier ones."""

    def __init__(self, conversation_store: ConversationStore) -> None:
        super().__init__()
        self._conversation_store = conversation_store

    def instructions(self) -> SystemPrompt:
        return SystemPrompt(_INSTRUCTIONS)

    @tool
    async def new_conversation(self) -> str:
        """Start a new conversation with the next user turn, without this history."""
        await self._conversation_store.start_conversation()
        return (
            "The next turn starts a new conversation. This one stays stored and "
            "searchable."
        )

    @tool(readonly=True)
    async def search_conversations(
        self, query: str, limit: Annotated[int, Field(ge=1, le=20)] = 8
    ) -> list[StoredMessage]:
        """Find messages from stored conversations that contain the query's words.

        Results are ranked by relevance. Words match inside compound words.
        """
        return await self._conversation_store.search(query, limit=limit)

    @tool(readonly=True)
    async def list_conversations(
        self, limit: Annotated[int, Field(ge=1, le=30)] = 10
    ) -> list[StoredConversation]:
        """List stored conversations, most recently active first, with their opening message."""
        return await self._conversation_store.recent_conversations(limit)

    @tool(readonly=True)
    async def read_conversation(
        self,
        conversation_id: str,
        offset: Annotated[int, Field(ge=0)] = 0,
        limit: Annotated[int, Field(ge=1, le=50)] = 20,
    ) -> ConversationTranscript:
        """Read a stored conversation's messages in order, starting at offset."""
        conversation = await self._conversation_store.conversation(conversation_id)
        if conversation is None:
            raise ToolError(f"No stored conversation has the ID {conversation_id}")
        messages = await self._conversation_store.messages(
            conversation_id, offset=offset, limit=limit
        )
        return ConversationTranscript(
            conversation_id=conversation_id,
            started_at=conversation.started_at,
            message_count=conversation.message_count,
            offset=offset,
            messages=messages,
        )

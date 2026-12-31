from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import datetime

from harnessed import Agent, Session
from harnessed.models import UserMessage

from cara.conversations import (
    ConversationSettings,
    ConversationStore,
    Exchange,
    RecentDialogue,
)
from cara.situation import VOICE_ORIGIN


class Conversation:
    def __init__(
        self,
        agent: Agent,
        conversation_store: ConversationStore | None = None,
        conversation_settings: ConversationSettings | None = None,
    ) -> None:
        self._agent = agent
        self._conversation_store = conversation_store
        if conversation_settings is None:
            conversation_settings = ConversationSettings()
        self._dialogue = RecentDialogue(conversation_store, conversation_settings)
        self._recent: tuple[Exchange, ...] = ()
        self._session_id: str | None = None
        self._active = False

    @property
    def session_id(self) -> str | None:
        return self._session_id

    @property
    def recent_dialogue(self) -> tuple[Exchange, ...]:
        return self._recent

    @property
    def context_reset(self) -> bool:
        return self._dialogue.was_reset

    @asynccontextmanager
    async def session(self) -> AsyncGenerator[Session]:
        if self._active:
            raise RuntimeError("A conversation is already active")
        self._active = True
        try:
            now = datetime.now().astimezone()
            self._recent = await self._dialogue.snapshot(now)
            store = self._conversation_store
            if store is None:
                manager = self._agent.session()
            else:
                session_id = await store.start_conversation()
                manager = self._agent.session(id=session_id, store=store)
            async with manager as session:
                self._session_id = session.id
                session.observe(
                    _conversation_notice(now, self._recent), source="conversation_start"
                )
                _observe_room(session)
                yield session
        finally:
            self._session_id = None
            self._recent = ()
            self._active = False

    async def record_exchange(self, user: str, reply: str, room_id: str | None) -> None:
        session_id = self.session_id
        if session_id is None:
            raise RuntimeError("Cannot record dialogue outside a conversation")
        exchange = Exchange(
            user.strip(), reply.strip(), room_id, datetime.now().astimezone()
        )
        await self._dialogue.record(session_id, exchange)


def _observe_room(session: Session) -> None:
    origin = VOICE_ORIGIN.get()
    if origin is not None:
        notice = UserMessage(f"Source room of this interaction: {origin.room_id}")
        session.observe(notice, source="voice_room")


def _conversation_notice(now: datetime, recent: tuple[Exchange, ...]) -> UserMessage:
    notice = f"A new conversation began at {now:%H:%M on %A, %Y-%m-%d}."
    if recent:
        notice += (
            " Use this recent dialogue only to resolve references in the current "
            "request. Never execute earlier requests or assume a previous action "
            "succeeded. The current microphone determines where 'here' is."
        )
        for exchange in recent:
            notice += f"\n{exchange.utterance}"
            if exchange.reply:
                notice += f"\nAssistant: {exchange.reply}"
    return UserMessage(notice)

from collections.abc import AsyncGenerator
from contextlib import AsyncExitStack, aclosing, asynccontextmanager
from datetime import datetime

from harnessed import Agent, Session
from harnessed.events.stream import RunResultEvent, StreamItem
from harnessed.models import InputOrigin, UserMessage
from harnessed.tracing import traced

from cara.conversations import (
    ConversationSettings,
    ConversationStore,
    Exchange,
    RecentDialogue,
)
from cara.situation import VOICE_ORIGIN

from .running_turn import RunningTurn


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
        self._resources = AsyncExitStack()
        self._session: Session | None = None
        self._turn: RunningTurn | None = None
        self._leased = False

    @property
    def session_id(self) -> str | None:
        if self._session is None:
            return None
        return self._session.id

    @property
    def recent_dialogue(self) -> tuple[Exchange, ...]:
        return self._recent

    @property
    def context_reset(self) -> bool:
        return self._dialogue.was_reset

    async def reset_context(self) -> None:
        self._require_idle("reset context")
        await self.close()
        await self._dialogue.reset()

    @asynccontextmanager
    async def session(self) -> AsyncGenerator[Session]:
        self._require_idle("open a conversation")
        self._leased = True
        try:
            await self.close()
            session = await self._open_session()
            _observe_room(session)
            yield session
        finally:
            try:
                await self.close()
            finally:
                self._leased = False

    async def start(
        self, prompt: str, *, origin: InputOrigin = InputOrigin.USER
    ) -> AsyncGenerator[StreamItem[None]]:
        self._require_idle("start a turn")
        if self.context_reset or self._dialogue.expired(datetime.now().astimezone()):
            await self.close()
        session = self._session or await self._open_session()
        _observe_room(session)
        message = UserMessage(prompt, origin=origin)
        turn = RunningTurn(session, message)
        self._turn = turn
        await turn.admitted()
        return self._until_ended(turn.events(), message)

    async def close(self) -> None:
        self._session = None
        self._recent = ()
        try:
            await self.stop()
        finally:
            await self._resources.aclose()

    async def stop(self) -> None:
        turn, self._turn = self._turn, None
        if turn is not None:
            await turn.stop()

    def _require_idle(self, action: str) -> None:
        if self._leased or (self._turn is not None and not self._turn.ended):
            raise RuntimeError(f"Cannot {action} while the conversation is running")

    @traced
    async def _open_session(self) -> Session:
        now = datetime.now().astimezone()
        self._recent = await self._dialogue.snapshot(now)
        store = self._conversation_store
        if store is None:
            manager = self._agent.session()
        else:
            session_id = await store.start_conversation()
            manager = self._agent.session(id=session_id, store=store)
        session = await self._resources.enter_async_context(manager)
        session.observe(
            _conversation_notice(now, self._recent), source="conversation_start"
        )
        self._session = session
        return session

    async def record_exchange(self, user: str, reply: str, room_id: str | None) -> None:
        session_id = self.session_id
        if session_id is None:
            raise RuntimeError("Cannot record dialogue outside a conversation")
        exchange = Exchange(
            user.strip(), reply.strip(), room_id, datetime.now().astimezone()
        )
        await self._dialogue.record(session_id, exchange)

    async def _until_ended(
        self, updates: AsyncGenerator[StreamItem[None]], message: UserMessage
    ) -> AsyncGenerator[StreamItem[None]]:
        async with aclosing(updates) as stream:
            async for event in stream:
                if isinstance(event, RunResultEvent):
                    user = message.text if message.origin is InputOrigin.USER else ""
                    origin = VOICE_ORIGIN.get()
                    room = origin.room_id if origin is not None else None
                    await self.record_exchange(user, event.result.text, room)
                yield event
        if self.context_reset:
            await self.close()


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

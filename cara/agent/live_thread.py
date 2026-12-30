from collections.abc import AsyncGenerator
from contextlib import (
    AbstractAsyncContextManager,
    AsyncExitStack,
    aclosing,
    asynccontextmanager,
)
from datetime import datetime, timedelta

from harnessed import Agent, Session
from harnessed.events.stream import StreamItem
from harnessed.models import InputOrigin, UserMessage
from harnessed.tracing import traced

from cara.situation import VOICE_ORIGIN
from cara.threads import ThreadSettings, ThreadStore

from .running_turn import RunningTurn

_CONVERSATION_STARTED = (
    "A new conversation began with the latest message, at {now:%H:%M on %A}."
)
_CONVERSATION_RESUMED = (
    "A new conversation began with the latest message, at {now:%H:%M on %A}. "
    "The previous one in this thread ended {pause} ago and is closed; the user "
    "has moved on from it. Answer the latest message as a request of its own "
    "and speak only to what it asks. The earlier messages are background: draw "
    "on them where the latest message refers back to them, and expect that "
    "things have changed since."
)


class LiveThread:
    def __init__(
        self,
        agent: Agent,
        thread_store: ThreadStore | None = None,
        thread_settings: ThreadSettings | None = None,
    ) -> None:
        self._agent = agent
        self._thread_store = thread_store
        if thread_settings is None:
            thread_settings = ThreadSettings()
        self._thread_settings = thread_settings
        self._resources = AsyncExitStack()
        self._session: Session | None = None
        self._thread_id: str | None = None
        self._thread_scope: str | None = None
        self._turn: RunningTurn | None = None
        self._leased = False

    @property
    def thread_id(self) -> str | None:
        if self._session is None:
            return None
        return self._session.id

    @asynccontextmanager
    async def session(self) -> AsyncGenerator[Session]:
        self._require_idle("open a conversation")
        self._leased = True
        try:
            session = await self._session_for_origin()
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
        session = await self._session_for_origin()
        _observe_room(session)
        message = UserMessage(prompt, origin=origin)
        turn = RunningTurn(session, message)
        self._turn = turn
        await turn.admitted()
        return self._until_ended(turn.events())

    async def close(self) -> None:
        self._session = None
        self._thread_id = None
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
            raise RuntimeError(f"Cannot {action} while the thread is running")

    @traced
    async def _session_for_origin(self) -> Session:
        origin = VOICE_ORIGIN.get()
        thread_scope = origin.thread_scope if origin is not None else None
        if self._thread_scope != thread_scope:
            await self.close()
            self._thread_scope = thread_scope
        if self._session is None:
            now = datetime.now().astimezone()
            manager, last_active_at = await self._open_session(now)
            session = await self._resources.enter_async_context(manager)
            notice = _conversation_notice(now, last_active_at)
            session.observe(notice, source="conversation_start")
            self._session = session
        return self._session

    async def _open_session(
        self, now: datetime
    ) -> tuple[AbstractAsyncContextManager[Session], datetime | None]:
        store = self._thread_store
        if store is None:
            return self._agent.session(), None
        latest = await store.latest_thread(scope=self._thread_scope)
        last_active_at = None
        if latest is None or self._thread_settings.starts_new_thread(
            latest.last_active_at, now
        ):
            thread_id = await store.start_thread(scope=self._thread_scope)
        else:
            thread_id = latest.thread_id
            if latest.message_count:
                last_active_at = latest.last_active_at
        self._thread_id = thread_id
        return store.session(self._agent, thread_id), last_active_at

    async def _until_ended(
        self, updates: AsyncGenerator[StreamItem[None]]
    ) -> AsyncGenerator[StreamItem[None]]:
        async with aclosing(updates) as stream:
            async for event in stream:
                yield event
        if await self._thread_replaced():
            await self.close()

    async def _thread_replaced(self) -> bool:
        store = self._thread_store
        if store is None or self._thread_id is None:
            return False
        latest = await store.latest_thread(scope=self._thread_scope)
        return latest is not None and latest.thread_id != self._thread_id


def _observe_room(session: Session) -> None:
    origin = VOICE_ORIGIN.get()
    if origin is not None:
        notice = UserMessage(f"Source room of this interaction: {origin.room_id}")
        session.observe(notice, source="voice_room")


def _conversation_notice(now: datetime, last_active_at: datetime | None) -> UserMessage:
    if last_active_at is None:
        return UserMessage(_CONVERSATION_STARTED.format(now=now))
    pause = _pause_length(now - last_active_at)
    return UserMessage(_CONVERSATION_RESUMED.format(now=now, pause=pause))


def _pause_length(pause: timedelta) -> str:
    minutes = int(pause.total_seconds() // 60)
    if minutes < 1:
        return "less than a minute"
    if minutes < 60:
        return _counted(minutes, "minute")
    hours = round(minutes / 60)
    if hours < 24:
        return f"about {_counted(hours, 'hour')}"
    days = round(hours / 24)
    return f"about {_counted(days, 'day')}"


def _counted(count: int, unit: str) -> str:
    return f"{count} {unit}" if count == 1 else f"{count} {unit}s"

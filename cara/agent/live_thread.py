import asyncio
from collections.abc import AsyncGenerator
from contextlib import (
    AbstractAsyncContextManager,
    AsyncExitStack,
    aclosing,
    asynccontextmanager,
)
from datetime import datetime, timedelta
from enum import StrEnum

from harnessed import Agent, Plugin, Session, hook
from harnessed.events.stream import StreamItem
from harnessed.hooks import Denial, Next, PreStep, StepDecision, ToolPolicy
from harnessed.models import Decision, InputOrigin, UserMessage
from harnessed.tracing import traced

from cara.situation import VOICE_ORIGIN
from cara.threads import ThreadSettings, ThreadStore

from .running_turn import RunningTurn

_STEERING_NOTICE = (
    "The user spoke during the last response. Apply their latest input "
    "to the ongoing request if it changes it. Reuse completed actions "
    "and tool results. Briefly reflect the changed detail in your answer "
    "so the user can hear what you understood. The voice layer handles "
    "standalone acknowledgements."
)
_ACKNOWLEDGED_NOTICE = (
    "While you worked on this request, the user already heard you say: "
    "“{text}” That only told them you are on it; it was not your answer. "
    "Finish the request and answer, without repeating what they heard."
)
_WITHDRAWN_NOTICE = (
    "The user had not finished speaking when you began on their last message. "
    "Disregard that message and anything you did for it; their complete "
    "message follows."
)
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


class ThreadState(StrEnum):
    IDLE = "idle"
    RUNNING = "running"
    PAUSED = "paused"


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
        self._paused = False
        self._leased = False
        self._tools_released = asyncio.Event()
        self._tools_released.set()
        self._acknowledged: list[str] = []

    @property
    def thread_id(self) -> str | None:
        if self._session is None:
            return None
        return self._session.id

    @property
    def state(self) -> ThreadState:
        if self._paused:
            return ThreadState.PAUSED
        if self._leased or (self._turn is not None and not self._turn.ended):
            return ThreadState.RUNNING
        return ThreadState.IDLE

    @asynccontextmanager
    async def session(self) -> AsyncGenerator[Session]:
        self._expect(ThreadState.IDLE, "open a conversation")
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
        self,
        prompt: str,
        *,
        tentative: bool = False,
        origin: InputOrigin = InputOrigin.USER,
    ) -> AsyncGenerator[StreamItem[None]]:
        self._expect(ThreadState.IDLE, "start a turn")
        session = await self._session_for_origin()
        if tentative:
            self._tools_released.clear()
        try:
            message = UserMessage(prompt, origin=origin)
            return await self._begin(session, message)
        except BaseException:
            self._tools_released.set()
            raise

    async def record_command(self, request: str, summary: str) -> None:
        self._expect(ThreadState.IDLE, "record a command")
        session = await self._session_for_origin()
        message = UserMessage(request, origin=InputOrigin.USER)
        result = UserMessage(
            f"Cara handled the preceding voice command directly. {summary} "
            "Do not repeat the action.",
            origin=InputOrigin.APPLICATION,
        )
        await session.append_message(message)
        await session.append_message(result)

    def acknowledged(self, text: str) -> None:
        if self.state is ThreadState.RUNNING:
            self._acknowledged.append(text)

    def confirm(self) -> None:
        self._tools_released.set()

    async def withdraw(self) -> None:
        await self.stop()
        await self.append_context(UserMessage(_WITHDRAWN_NOTICE))

    def pause(self) -> None:
        self._paused = True
        if self._turn is not None:
            self._turn.hold()

    async def resume(self, correction: str) -> AsyncGenerator[StreamItem[None]]:
        self._expect(ThreadState.PAUSED, "resume")
        session = await self._session_for_origin()
        notice = UserMessage(_STEERING_NOTICE)
        session.observe(notice, source="voice_steering")
        turn = self._turn
        message = UserMessage(correction, origin=InputOrigin.USER)
        if turn is not None and await turn.steer(message):
            self._paused = False
            return self._until_ended(turn.events())
        await self.stop()
        return await self._begin(session, message)

    async def close(self) -> None:
        self._session = None
        self._thread_id = None
        try:
            await self.stop()
        finally:
            await self._resources.aclose()

    async def stop(self) -> None:
        turn = self._turn
        self._turn = None
        self._paused = False
        try:
            if turn is not None:
                await turn.stop()
        finally:
            self._tools_released.set()

    async def append_context(self, message: UserMessage) -> None:
        if self._session is not None:
            await self._session.append_message(message)

    def _expect(self, state: ThreadState, action: str) -> None:
        if self.state is not state:
            raise RuntimeError(f"Cannot {action} while the thread is {self.state}")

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
            tool_gate = _ToolGate(self._tools_released)
            await self._resources.enter_async_context(session.mount(tool_gate))
            note = _AcknowledgementNote(self._acknowledged)
            await self._resources.enter_async_context(session.mount(note))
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

    async def _begin(
        self, session: Session, prompt: UserMessage
    ) -> AsyncGenerator[StreamItem[None]]:
        _observe_room(session)
        self._acknowledged.clear()
        turn = RunningTurn(session, prompt)
        self._turn = turn
        await turn.admitted()
        return self._until_ended(turn.events())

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


class _ToolGate(Plugin):
    def __init__(self, released: asyncio.Event) -> None:
        super().__init__()
        self._released = released

    @hook(ToolPolicy)
    async def _wait_for_release(
        self, _event: ToolPolicy, next_: Next[Decision | Denial]
    ) -> Decision | Denial:
        await self._released.wait()
        return await next_()


class _AcknowledgementNote(Plugin):
    def __init__(self, acknowledged: list[str]) -> None:
        super().__init__()
        self._acknowledged = acknowledged

    @hook(PreStep)
    async def _note_acknowledged(
        self, event: PreStep, next_: Next[StepDecision]
    ) -> StepDecision:
        if self._acknowledged:
            text = " ".join(self._acknowledged)
            self._acknowledged.clear()
            notice = UserMessage(_ACKNOWLEDGED_NOTICE.format(text=text))
            event.session.observe(notice, source="voice_acknowledgement")
        return await next_()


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

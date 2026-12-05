import asyncio
from collections.abc import AsyncGenerator
from contextlib import AbstractAsyncContextManager, AsyncExitStack, aclosing
from datetime import datetime, timedelta
from enum import StrEnum

from harnessed import Plugin, Session, events, hook
from harnessed.events.stream import StreamItem
from harnessed.hooks import Next, PreStep, StepDecision, ToolPolicy
from harnessed.models import Decision, UserMessage
from harnessed.runtime.handles import RunStream
from harnessed.tracing import traced

from cara.situation import VOICE_ORIGIN
from cara.threads import StoredThread, ThreadContinuation, ThreadSettings, ThreadStore

from .runs import SessionOpener, run_updates, steer_running_turn

# How much of the latest thread a continuation check sees: the last exchanges.
_RECENT_MESSAGES = 4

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
# Observed, so the thread's stored messages stay what was said. An observation
# follows the message that opens the conversation.
_CONVERSATION_STARTED = (
    "A new conversation began with the latest message, at {now:%H:%M on %A}."
)
# Stated as the behavior to show, however short the pause: a conversation ends
# when the user stops talking, so whatever they say next is a fresh request.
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
    """The thread the assistant talks in, and the turn that runs on it.

    A turn belongs to the thread, not to its listener: closing a turn's events
    never ends it. ``pause`` holds the thread while the user speaks over it,
    ``resume`` continues with what they said, and ``stop`` ends the turn.

    A tentative turn starts before the user has surely finished speaking. It
    thinks ahead, but holds its tool calls until ``confirm``; ``withdraw`` ends
    it when the user went on speaking.

    With a store, the live thread continues the latest stored thread unless the
    settings say it is over, so the history survives closed voice conversations
    and restarts. Within the settings, ``thread_continuation`` may still judge
    by the opening prompt that it starts something new. When a turn starts a new
    thread, the next turn opens it.

    Each time the thread is opened, the model learns that a new conversation
    begins, what time it is and how long ago the previous one ended, so a
    continued thread does not read as one unbroken exchange.
    """

    def __init__(
        self,
        agent: SessionOpener,
        thread_store: ThreadStore | None = None,
        thread_settings: ThreadSettings | None = None,
        *,
        thread_continuation: ThreadContinuation | None = None,
    ) -> None:
        self._agent = agent
        self._thread_store = thread_store
        if thread_settings is None:
            thread_settings = ThreadSettings()
        self._thread_settings = thread_settings
        self._thread_continuation = thread_continuation
        self._resources = AsyncExitStack()
        self._session: Session | None = None
        self._thread_id: str | None = None
        self._thread_scope: str | None = None
        self._turn: _Turn | None = None
        self._paused = False
        # Cleared while a tentative turn is unconfirmed; see _ToolGate.
        self._tools_released = asyncio.Event()
        self._tools_released.set()
        # What the voice layer said for the running turn; see _AcknowledgementNote.
        self._acknowledged: list[str] = []

    @property
    def thread_id(self) -> str | None:
        """The open thread's ID, which is also its session's; None before a turn."""
        if self._session is None:
            return None
        return self._session.id

    @property
    def state(self) -> ThreadState:
        if self._paused:
            return ThreadState.PAUSED
        if self._turn is not None and not self._turn.ended:
            return ThreadState.RUNNING
        return ThreadState.IDLE

    async def start(
        self, prompt: str, *, tentative: bool = False
    ) -> AsyncGenerator[StreamItem[None]]:
        """Begin a turn on the idle thread and return its events.

        A tentative turn runs no tool until ``confirm`` or ``withdraw``.
        """
        self._expect(ThreadState.IDLE, "start a turn")
        session = await self._session_for_origin(prompt)
        if tentative:
            self._tools_released.clear()
        try:
            return await self._begin(session, prompt)
        except BaseException:
            self._tools_released.set()
            raise

    def acknowledged(self, text: str) -> None:
        """Note that the user heard ``text`` while the running turn works.

        Its next step learns of it, so the answer goes on from there instead
        of saying the same again.
        """
        if self.state is ThreadState.RUNNING:
            self._acknowledged.append(text)

    def confirm(self) -> None:
        """Let the tentative turn run its tools; the user has finished speaking."""
        self._tools_released.set()

    async def withdraw(self) -> None:
        """End the tentative turn because the user went on speaking."""
        await self.stop()
        await self.append_context(UserMessage(_WITHDRAWN_NOTICE))

    def pause(self) -> None:
        """Hold the thread while the user speaks over it.

        A running turn completes its current step and then waits. Nothing here
        waits for that, so capturing the user is never delayed.
        """
        self._paused = True
        if self._turn is not None:
            self._turn.hold()

    async def resume(self, correction: str) -> AsyncGenerator[StreamItem[None]]:
        """Continue the paused thread with what the user said meanwhile.

        A held turn applies the correction in its next step, and the returned
        events begin there. A turn that already ended is followed by a new one.
        """
        self._expect(ThreadState.PAUSED, "resume")
        session = await self._session_for_origin(correction)
        notice = UserMessage(_STEERING_NOTICE)
        session.observe(notice, source="voice_steering")
        turn = self._turn
        if turn is not None and await turn.steer(correction):
            self._paused = False
            return self._until_ended(turn.events())
        await self.stop()
        return await self._begin(session, correction)

    async def close(self) -> None:
        self._session = None
        self._thread_id = None
        try:
            await self.stop()
        finally:
            await self._resources.aclose()

    async def stop(self) -> None:
        """End the running or held turn and return to idle."""
        turn = self._turn
        self._turn = None
        self._paused = False
        try:
            if turn is not None:
                await turn.stop()
        finally:
            # Released only now, so a held tool call of the stopped turn never runs.
            self._tools_released.set()

    async def append_context(self, message: UserMessage) -> None:
        if self._session is not None:
            await self._session.append_message(message)

    def _expect(self, state: ThreadState, action: str) -> None:
        if self.state is not state:
            raise RuntimeError(f"Cannot {action} while the thread is {self.state}")

    @traced
    async def _session_for_origin(self, prompt: str) -> Session:
        """The open session, or one opened for ``prompt`` in the origin's scope."""
        origin = VOICE_ORIGIN.get()
        thread_scope = origin.thread_scope if origin is not None else None
        if self._thread_scope != thread_scope:
            await self.close()
            self._thread_scope = thread_scope
        if self._session is None:
            now = datetime.now().astimezone()
            manager, last_active_at = await self._open_session(now, prompt)
            session = await self._resources.enter_async_context(manager)
            # A process that died while a turn was held left its thread paused.
            await session.resume()
            notice = _conversation_notice(now, last_active_at)
            session.observe(notice, source="conversation_start")
            tool_gate = _ToolGate(self._tools_released)
            await self._resources.enter_async_context(session.mount(tool_gate))
            note = _AcknowledgementNote(self._acknowledged)
            await self._resources.enter_async_context(session.mount(note))
            self._session = session
        return self._session

    async def _open_session(
        self, now: datetime, prompt: str
    ) -> tuple[AbstractAsyncContextManager[Session], datetime | None]:
        """The session to talk in and, when it continues an exchange, when that ended."""
        store = self._thread_store
        if store is None:
            return self._agent.session(), None
        latest = await store.latest_thread(scope=self._thread_scope)
        last_active_at = None
        if latest is None or await self._starts_new_thread(store, latest, now, prompt):
            thread_id = await store.start_thread(scope=self._thread_scope)
        else:
            thread_id = latest.thread_id
            # A thread without messages, such as one new_thread started, has no past.
            if latest.message_count:
                last_active_at = latest.last_active_at
        self._thread_id = thread_id
        return self._agent.session(id=thread_id, store=store), last_active_at

    async def _starts_new_thread(
        self, store: ThreadStore, latest: StoredThread, now: datetime, prompt: str
    ) -> bool:
        """Whether ``prompt`` opens a new thread instead of continuing ``latest``."""
        if self._thread_settings.starts_new_thread(latest.last_active_at, now):
            return True
        thread_continuation = self._thread_continuation
        # A thread without messages has nothing to continue or to leave behind.
        if thread_continuation is None or not latest.message_count:
            return False
        offset = max(0, latest.message_count - _RECENT_MESSAGES)
        recent = await store.messages(
            latest.thread_id, offset=offset, limit=_RECENT_MESSAGES
        )
        pause = now - latest.last_active_at
        continues = await thread_continuation(prompt, recent, pause)
        return not continues

    async def _begin(
        self, session: Session, prompt: str
    ) -> AsyncGenerator[StreamItem[None]]:
        origin = VOICE_ORIGIN.get()
        if origin is not None:
            notice = UserMessage(f"Source room of this interaction: {origin.room_id}")
            session.observe(notice, source="voice_room")
        # Said for an earlier turn, it must not reach this one.
        self._acknowledged.clear()
        turn = _Turn(session, prompt)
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
    """Hold every tool call of the live thread while a tentative turn is unconfirmed.

    The model may already answer, but nothing acts on the world before the user
    has finished speaking.
    """

    def __init__(self, released: asyncio.Event) -> None:
        super().__init__()
        # Passed in, since harnessed activates its own instance from these arguments.
        self._released = released

    @hook(ToolPolicy)
    async def _wait_for_release(
        self, event: ToolPolicy, next_: Next[Decision]
    ) -> Decision:
        await self._released.wait()
        return await next_()


class _AcknowledgementNote(Plugin):
    """Tell the next step of the live thread what the user already heard for its turn."""

    def __init__(self, acknowledged: list[str]) -> None:
        super().__init__()
        # Passed in, since harnessed activates its own instance from these arguments.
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


class _Turn:
    """One session run and its observation, which lasts as long as the run.

    The run is observed even while nobody listens, so its approvals stay
    answered and the session never drops a listener that fell behind.
    """

    def __init__(self, session: Session, prompt: str) -> None:
        self._session = session
        self._run: RunStream[None] | None = None
        self._admitted = asyncio.Event()
        self._events: asyncio.Queue[StreamItem[None]] = asyncio.Queue()
        self._failure: Exception | None = None
        self._hold: asyncio.Task[None] | None = None
        self._correction_id: str | None = None
        self._observation = asyncio.create_task(self._observe(prompt))

    @property
    def ended(self) -> bool:
        return self._observation.done()

    async def admitted(self) -> None:
        """Wait until the session accepted the prompt, raising what rejected it."""
        await self._admitted.wait()
        if self._run is None and self._failure is not None:
            raise self._failure

    async def events(self) -> AsyncGenerator[StreamItem[None]]:
        """Yield what the run did since it began or was last corrected."""
        queue = self._events
        while True:
            try:
                event = await queue.get()
            except asyncio.QueueShutDown:
                break
            yield event
        if self._failure is not None:
            raise self._failure

    def hold(self) -> None:
        """Ask the session to wait at its next step boundary."""
        if self.ended or self._hold is not None:
            return
        # Started eagerly, so the request is in line before a later resume.
        loop = asyncio.get_running_loop()
        self._hold = asyncio.eager_task_factory(loop, self._session.pause())

    async def steer(self, correction: str) -> bool:
        """Give the held run the correction; False when the run already ended."""
        await self._admitted.wait()
        run = self._run
        if run is None or run.done():
            return False
        correction_id = await steer_running_turn(self._session, run, correction)
        if correction_id is None:
            return False
        # Playback of the earlier steps was interrupted. Only the revised ones count.
        self._events = asyncio.Queue()
        self._correction_id = correction_id
        await self._release()
        return True

    async def stop(self) -> None:
        """Cancel the run and end its observation."""
        try:
            await self._admitted.wait()
            await self._release()
            if self._run is not None:
                await self._run.cancel()
        finally:
            self._observation.cancel()
            await asyncio.gather(self._observation, return_exceptions=True)

    async def _observe(self, prompt: str) -> None:
        try:
            async with self._session.stream(prompt) as run:
                self._run = run
                self._admitted.set()
                updates = run_updates(self._session, aiter(run))
                async with aclosing(updates) as stream:
                    async for event in stream:
                        self._record(event)
        except Exception as error:  # noqa: BLE001 - propagate run failures to listeners
            self._failure = error
        finally:
            self._admitted.set()
            self._events.shutdown()

    def _record(self, event: StreamItem[None]) -> None:
        correction_id = self._correction_id
        if correction_id is not None:
            if not _requests_with(event, correction_id):
                return
            self._correction_id = None
        self._events.put_nowait(event)

    async def _release(self) -> None:
        hold = self._hold
        self._hold = None
        if hold is None:
            return
        try:
            await self._session.resume()
        finally:
            await asyncio.gather(hold, return_exceptions=True)


def _conversation_notice(now: datetime, last_active_at: datetime | None) -> UserMessage:
    """Tell the model when the conversation begins and how long the thread rested."""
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


def _requests_with(event: StreamItem[None], message_id: str) -> bool:
    return isinstance(event, events.ModelRequestedEvent) and any(
        isinstance(message, UserMessage) and message.id == message_id
        for message in event.request.messages
    )

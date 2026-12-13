from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import AbstractAsyncContextManager
from typing import Protocol

from harnessed import Session, events
from harnessed.errors import SessionStateError
from harnessed.events.stream import StreamItem, TurnResultEvent
from harnessed.models import UserMessage
from harnessed.runtime.handles import RunHandle
from harnessed.sessions import SessionStore


class SessionOpener(Protocol):
    """Opens the sessions of one agent: standalone, or bound to a host."""

    def session(
        self,
        *,
        id: str | None = None,  # noqa: A002 -- the keyword harnessed sessions take
        store: SessionStore | None = None,
    ) -> AbstractAsyncContextManager[Session]: ...


class StreamedText:
    """Keep distinct parts of an assistant message separate as they arrive."""

    def __init__(self) -> None:
        self._previous: events.Text.DeltaEvent | None = None

    def format_delta(self, event: events.Text.DeltaEvent) -> str:
        previous = self._previous
        self._previous = event
        if (
            previous is not None
            and previous.message_id == event.message_id
            and previous.text_part is not None
            and event.text_part is not None
            and previous.text_part.index != event.text_part.index
        ):
            return "\n" + event.text
        return event.text


async def steer_running_turn(
    session: Session, run: RunHandle[None], prompt: UserMessage
) -> str | None:
    """Add ``prompt`` to the running turn; return its message id, or None once it ended."""
    try:
        item = await session.inbox.steer(prompt, during_run=run.id)
    except SessionStateError:
        # A committed turn can still be notifying hooks before its handle resolves.
        if not run.done() and not any(
            turn.closed and turn.start.input_id == run.id
            for turn in reversed(session.log.turns)
        ):
            raise
        return None
    return item.id


async def run_updates[T](
    session: Session, stream: AsyncIterator[StreamItem[T]]
) -> AsyncGenerator[StreamItem[T]]:
    async for event in stream:
        if isinstance(event, events.Approval.NeededEvent):
            await session.approvals.deny(event.request_id)
        elif isinstance(event, TurnResultEvent) and not event.result.completed:
            raise RuntimeError(f"Agent turn ended with {event.result.stop_reason}")
        else:
            yield event

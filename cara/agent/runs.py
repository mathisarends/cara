from collections.abc import AsyncGenerator, AsyncIterator

from harnessed import Session
from harnessed.errors import SessionStateError
from harnessed.events import ApprovalNeededEvent, TextDeltaEvent
from harnessed.events.stream import StreamItem, TurnResultEvent
from harnessed.models import UserMessage
from harnessed.runtime.handles import RunHandle


class StreamedText:
    def __init__(self) -> None:
        self._previous: TextDeltaEvent | None = None

    def format_delta(self, event: TextDeltaEvent) -> str:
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
    try:
        item = await session.inbox.steer(prompt, during_run=run.id)
    except SessionStateError:
        committed = any(
            turn.closed and turn.start.input_id == run.id
            for turn in reversed(session.log.turns)
        )
        if not run.done() and not committed:
            raise
        return None
    return item.id


async def run_updates[T](
    session: Session, stream: AsyncIterator[StreamItem[T]]
) -> AsyncGenerator[StreamItem[T]]:
    async for event in stream:
        if isinstance(event, ApprovalNeededEvent):
            await session.approvals.deny(event.request_id)
        elif isinstance(event, TurnResultEvent) and not event.result.completed:
            raise RuntimeError(f"Agent turn ended with {event.result.stop_reason}")
        else:
            yield event

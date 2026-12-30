from collections.abc import AsyncGenerator, AsyncIterator

from harnessed import Session
from harnessed.events import ApprovalNeededEvent, TextDeltaEvent
from harnessed.events.stream import RunResultEvent, StreamItem


class StreamedText:
    def __init__(self) -> None:
        self._previous: TextDeltaEvent | None = None

    def format_delta(self, event: TextDeltaEvent) -> str:
        previous, self._previous = self._previous, event
        if previous is not None and _starts_new_part(previous, event):
            return "\n" + event.text
        return event.text


def _starts_new_part(previous: TextDeltaEvent, event: TextDeltaEvent) -> bool:
    if previous.message_id != event.message_id:
        return False
    if previous.text_part is None or event.text_part is None:
        return False
    return previous.text_part.index != event.text_part.index


async def run_updates[T](
    session: Session, stream: AsyncIterator[StreamItem[T]]
) -> AsyncGenerator[StreamItem[T]]:
    async for event in stream:
        match event:
            case ApprovalNeededEvent():
                await session.approvals.deny(event.request_id)
            case RunResultEvent() if not event.result.completed:
                raise RuntimeError(f"Agent turn ended with {event.result.outcome}")
            case _:
                yield event

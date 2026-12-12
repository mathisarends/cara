from contextvars import ContextVar
from typing import Any

from harnessed import RunResult
from harnessed.events.stream import TurnResultEvent
from harnessed.models import UserMessage

from .runs import SessionOpener, run_updates

# True while an isolated background turn runs, such as a routine or a check.
ISOLATED_TURN = ContextVar[bool]("cara.isolated_turn", default=False)


class IsolatedTurns:
    """Run single turns in fresh sessions that no thread records.

    Background work such as a routine uses them, so its tool calls stay out of
    the live thread. While such a turn runs, ``ISOLATED_TURN`` is true, so
    plugins can keep what belongs to the user's thread out of it.
    """

    def __init__(self, agent: SessionOpener) -> None:
        self._agent = agent

    async def run(self, prompt: str) -> str:
        """Run ``prompt`` to completion and return the assistant's final text."""
        result = await self._result(prompt, None)
        return result.text

    async def answer[T](self, prompt: str, output: type[T]) -> T:
        """Run ``prompt`` to completion and return its validated structured answer."""
        result = await self._result(prompt, output)
        return result.output

    async def _result(self, prompt: str, output: type[Any] | None) -> RunResult[Any]:
        result: RunResult[Any] | None = None
        message = UserMessage(prompt)
        token = ISOLATED_TURN.set(True)
        try:
            async with (
                self._agent.session() as session,
                session.stream(message, output=output) as run,
            ):
                async for event in run_updates(session, aiter(run)):
                    if isinstance(event, TurnResultEvent):
                        result = event.result
        finally:
            ISOLATED_TURN.reset(token)
        if result is None:
            raise RuntimeError("The isolated turn ended without a result")
        return result

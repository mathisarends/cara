from contextvars import ContextVar
from typing import Any

from harnessed import Agent, RunResult
from harnessed.events import ApprovalNeededEvent
from harnessed.events.stream import RunResultEvent
from harnessed.models import UserMessage

ISOLATED_TURN = ContextVar[bool]("cara.isolated_turn", default=False)


class IsolatedTurns:
    def __init__(self, agent: Agent) -> None:
        self._agent = agent

    async def run(self, prompt: str) -> str:
        result = await self._result(prompt, None)
        return result.text

    async def answer[T](self, prompt: str, output: type[T]) -> T:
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
                async for event in run:
                    match event:
                        case ApprovalNeededEvent(request_id=request_id):
                            await session.approvals.deny(request_id)
                        case RunResultEvent():
                            result = event.result
        finally:
            ISOLATED_TURN.reset(token)
        if result is None:
            raise RuntimeError("The isolated turn ended without a result")
        if not result.completed:
            raise RuntimeError(f"Agent turn ended with {result.outcome}")
        return result

import asyncio
from collections.abc import AsyncGenerator
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class PromptActivation:
    prompt: str
    room_id: str | None = None
    delivery: asyncio.Future[bool] | None = None
    verbatim: bool = False

    def finish(self, *, delivered: bool) -> None:
        if self.delivery is not None and not self.delivery.done():
            self.delivery.set_result(delivered)


class ProactivePrompts:
    """Prompts for turns the assistant starts on its own, such as a due reminder.

    Producers submit prompts at any time; the channel that runs the live
    thread takes them in order once it can start a turn.
    """

    def __init__(self) -> None:
        self._prompts: asyncio.Queue[PromptActivation] = asyncio.Queue()

    def submit(
        self, prompt: str, *, room_id: str | None = None, verbatim: bool = False
    ) -> PromptActivation:
        delivery = (
            asyncio.get_running_loop().create_future() if room_id is not None else None
        )
        scheduled = PromptActivation(prompt, room_id, delivery, verbatim)
        self._prompts.put_nowait(scheduled)
        return scheduled

    async def prompts(self) -> AsyncGenerator[PromptActivation]:
        while True:
            yield await self._prompts.get()

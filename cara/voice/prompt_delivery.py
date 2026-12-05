from collections import deque

from cara.agent import PromptActivation


class PromptDelivery:
    """Track queued and playing prompts until the voice channel confirms delivery."""

    def __init__(self) -> None:
        self._waiting: deque[PromptActivation] = deque()
        self._active: PromptActivation | None = None

    @property
    def next_prompt(self) -> PromptActivation | None:
        return self._waiting[0] if self._waiting else None

    def enqueue(self, prompt: PromptActivation) -> None:
        self._waiting.append(prompt)

    def started(self) -> None:
        self._active = self._waiting.popleft()

    def close(self) -> None:
        self.finish(delivered=False)
        while self._waiting:
            self.reject_next()

    def reject_next(self) -> None:
        prompt = self._waiting.popleft()
        prompt.finish(delivered=False)

    def finish(self, *, delivered: bool) -> None:
        if self._active is not None:
            self._active.finish(delivered=delivered)
            self._active = None

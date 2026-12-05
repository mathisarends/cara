from collections.abc import Sequence
from datetime import timedelta
from typing import Protocol

from harnessed.kernel import Key

from .store import StoredMessage


class ThreadContinuation(Protocol):
    async def __call__(
        self, prompt: str, recent: Sequence[StoredMessage], pause: timedelta
    ) -> bool:
        """Whether ``prompt`` goes on with the thread it would open.

        ``recent`` are the thread's last messages, oldest first, and ``pause``
        is how long ago it was last active. False starts a new thread.
        """
        ...


THREAD_CONTINUATION = Key[ThreadContinuation]("cara.threads.continuation")

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Mapping
from time import monotonic

logger = logging.getLogger(__name__)

_CONFIRMATION_SECONDS = 0.3
_SAME_UTTERANCE_SECONDS = 1.0


class NearestMicrophone:
    def __init__(
        self,
        prominences: Mapping[str, Callable[[], float]],
        *,
        confirmation_seconds: float = _CONFIRMATION_SECONDS,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        self._prominences = prominences
        self._confirmation_seconds = confirmation_seconds
        self._clock = clock
        self._utterance: _Utterance | None = None

    async def is_nearest(self, microphone: str) -> bool:
        if len(self._prominences) == 1:
            return True
        utterance = self._current_utterance()
        return await utterance.belongs_to(microphone, self._confirmation_seconds)

    def _current_utterance(self) -> _Utterance:
        now = self._clock()
        utterance = self._utterance
        if utterance is None or now - utterance.began_at > _SAME_UTTERANCE_SECONDS:
            measured = {name: measure() for name, measure in self._prominences.items()}
            levels = ", ".join(f"{name} {db:.0f} dB" for name, db in measured.items())
            logger.info("Wake word above each microphone's own noise: %s", levels)
            utterance = _Utterance(measured, now)
            self._utterance = utterance
        return utterance


class _Utterance:
    def __init__(self, prominences: Mapping[str, float], began_at: float) -> None:
        self._began_at = began_at
        self._ranking = sorted(prominences, key=prominences.__getitem__, reverse=True)
        self._heard_by: set[str] = set()
        self._changed = asyncio.Condition()

    @property
    def began_at(self) -> float:
        return self._began_at

    async def belongs_to(self, microphone: str, confirmation_seconds: float) -> bool:
        nearer = self._ranking[: self._ranking.index(microphone)]
        async with self._changed:
            self._heard_by.add(microphone)
            self._changed.notify_all()
            try:
                async with asyncio.timeout(confirmation_seconds):
                    await self._changed.wait_for(
                        lambda: not nearer or not self._heard_by.isdisjoint(nearer)
                    )
            except TimeoutError:
                return True
        return not nearer

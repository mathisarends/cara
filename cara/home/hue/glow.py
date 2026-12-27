from collections.abc import Callable
from math import cos, exp, tau

from .rules import Activity


class VoiceGlow:
    def __init__(self) -> None:
        self._activity = Activity.IDLE
        self._speech_level: Callable[[], float] | None = None
        self._phase_start: float | None = None
        self._last_sample = 0.0
        self._level = 0.0

    def show(
        self, activity: Activity, speech_level: Callable[[], float] | None, now: float
    ) -> None:
        self._activity = activity
        self._speech_level = speech_level
        self._phase_start = None if activity == Activity.LISTENING else now
        self._last_sample = now
        if activity == Activity.IDLE:
            self._level = 0.0

    def heard_speech(self, now: float) -> None:
        if self._activity == Activity.LISTENING and self._phase_start is None:
            self._phase_start = now

    def sample(self, now: float) -> float:
        elapsed = now - self._last_sample
        self._last_sample = now
        if self._activity == Activity.SPEAKING and self._speech_level is not None:
            voice = min(1.0, max(0.0, self._speech_level()))
            target = voice**1.6
            smoothing = 0.032 if target > self._level else 0.10
        else:
            target = self._listening_or_thinking(now)
            smoothing = 0.085 if target > self._level else 0.30
        self._level += (target - self._level) * (1 - exp(-elapsed / smoothing))
        return self._level

    def _listening_or_thinking(self, now: float) -> float:
        if self._phase_start is None:
            return 0.0
        age = now - self._phase_start
        if self._activity == Activity.LISTENING:
            return 0.80 + 0.20 * exp(-age / 0.55)
        if self._activity == Activity.THINKING:
            return 0.18 + 0.05 * cos(tau * age / 4.8)
        return 0.0


def ambient_brightness(base: float, level: float) -> float:
    if base > 96:
        return base - 6 * level
    lift = min(11.0, 0.20 * base + 0.10 * max(0.0, base - 10), 100 - base)
    return base + lift * level

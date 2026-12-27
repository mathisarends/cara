from collections import deque
from dataclasses import dataclass
from math import log10

import numpy as np

from cara.audio import AudioFormat

_QUIET_SPEECH_DBFS = -48
_LOUD_SPEECH_DBFS = -12
_SPEECH_RANGE_DB = _LOUD_SPEECH_DBFS - _QUIET_SPEECH_DBFS
_ACTIVE_PEAK = 96


def audible_pcm(pcm: bytes) -> bool:
    samples = np.frombuffer(pcm, dtype="<i2", count=len(pcm) // 2)
    return bool(
        samples.size
        and (samples.max() >= _ACTIVE_PEAK or samples.min() <= -_ACTIVE_PEAK)
    )


@dataclass(frozen=True, slots=True)
class _LevelWindow:
    start: float
    end: float
    level: float


class SpeechEnvelope:
    def __init__(self, audio_format: AudioFormat) -> None:
        self._samples_per_second = audio_format.sample_rate * audio_format.channels
        self._window = max(1, audio_format.sample_rate // 50) * audio_format.channels
        self._windows: deque[_LevelWindow] = deque()
        self._origin: float | None = None
        self._end = 0.0

    def start(self, now: float) -> None:
        self._origin = now

    def append(self, pcm: bytes, now: float) -> None:
        position = self._position(now)
        self._end = max(self._end, position)
        samples = np.frombuffer(pcm, dtype="<i2", count=len(pcm) // 2)
        for offset in range(0, len(samples), self._window):
            window = samples[offset : offset + self._window].astype(np.float32)
            power = float(window @ window) / (len(window) * 32768**2)
            loudness_dbfs = 10 * log10(max(power, 1e-10))
            level = (loudness_dbfs - _QUIET_SPEECH_DBFS) / _SPEECH_RANGE_DB
            level = min(1.0, max(0.0, level))
            start = self._end
            self._end += len(window) / self._samples_per_second
            level_window = _LevelWindow(start, self._end, level)
            self._windows.append(level_window)

    def level(self, now: float) -> float:
        if self._origin is None:
            return 0.0
        position = self._position(now)
        if self._windows and self._windows[0].start <= position:
            return self._windows[0].level
        return 0.0

    def _position(self, now: float) -> float:
        position = 0.0 if self._origin is None else now - self._origin
        while self._windows and self._windows[0].end <= position:
            self._windows.popleft()
        return position

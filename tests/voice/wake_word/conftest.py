from collections.abc import Iterator

import pytest

from cara.audio import AudioFormat
from cara.voice.wake_word import WakeWord, switchable


class _Detector:
    def __init__(self, wake_word: WakeWord, scores: Iterator[float | None]) -> None:
        self.wake_word = wake_word
        self._scores = scores
        self.calls: list[tuple[bytes, AudioFormat]] = []
        self.reset_count = 0

    async def detect(self, pcm: bytes, audio_format: AudioFormat) -> float | None:
        self.calls.append((pcm, audio_format))
        return next(self._scores)

    def reset(self) -> None:
        self.reset_count += 1


@pytest.fixture
def detector_factory(monkeypatch):
    created: list[_Detector] = []

    def install(*scores: float | None) -> list[_Detector]:
        def create(wake_word: WakeWord, *, threshold: float) -> _Detector:
            detector = _Detector(wake_word, iter(scores))
            created.append(detector)
            return detector

        monkeypatch.setattr(switchable, "WakeWordDetector", create)
        return created

    return install

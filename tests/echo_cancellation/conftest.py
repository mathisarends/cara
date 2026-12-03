from collections.abc import Callable

import numpy as np
import pytest

_VOICE_RATE = 16_000


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> _Clock:
    return _Clock()


@pytest.fixture
def voice() -> Callable[[int, int], np.ndarray]:
    """Synthesize 16 kHz speech-like audio from a seed and a length in seconds."""
    return _voice


def _voice(seed: int, seconds: int) -> np.ndarray:
    """Voiced harmonics, breath and a varying syllable envelope."""
    rng = np.random.default_rng(seed)
    t = np.arange(seconds * _VOICE_RATE) / _VOICE_RATE
    changes = np.arange(0, seconds + 0.1, 0.1)
    pitch = np.interp(t, changes, rng.uniform(95, 235, changes.size))
    phase = 2 * np.pi * np.cumsum(pitch) / _VOICE_RATE
    voiced = sum(
        np.sin(n * phase + rng.uniform(-np.pi, np.pi)) / n for n in range(1, 14)
    )
    breath = np.convolve(rng.standard_normal(t.size), [0.2, 0.5, 0.2], mode="same")
    envelope = 0.15 + 0.85 * np.sin(2 * np.pi * (1.7 * t + 0.06 * np.sin(3 * t))) ** 2
    return 0.23 * envelope * (voiced + 0.3 * breath)

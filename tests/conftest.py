from collections.abc import Callable
from pathlib import Path

import numpy as np
import pytest


class _Clock:
    """Stands in for ``monotonic``; time passes only when the test moves ``now``."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> _Clock:
    return _Clock()


@pytest.fixture
def pcm() -> Callable[..., bytes]:
    def encode(*samples: int) -> bytes:
        return np.asarray(samples, dtype="<i2").tobytes()

    return encode


@pytest.fixture
def example_skills() -> Path:
    """The skills a new workspace copies into ``~/.cara/skills``."""
    return Path(__file__).parents[1] / "examples" / "skills"

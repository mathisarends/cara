from collections.abc import Callable
from pathlib import Path

import numpy as np
import pytest


@pytest.fixture
def pcm() -> Callable[..., bytes]:
    def encode(*samples: int) -> bytes:
        return np.asarray(samples, dtype="<i2").tobytes()

    return encode


@pytest.fixture
def example_skills() -> Path:
    """The skills a new workspace copies into ``~/.cara/skills``."""
    return Path(__file__).parents[1] / "examples" / "skills"

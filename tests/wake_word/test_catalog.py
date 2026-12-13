import pytest

from cara.extensions.wake_word import WakeWord, WakeWordSettings
from cara.extensions.wake_word.switchable import create_detector


@pytest.mark.parametrize("wake_word", list(WakeWord))
def test_every_wake_word_loads_its_model(wake_word: WakeWord) -> None:
    settings = WakeWordSettings(wake_word=wake_word)

    detector = create_detector(settings)

    assert detector.names == (wake_word.model.label,)

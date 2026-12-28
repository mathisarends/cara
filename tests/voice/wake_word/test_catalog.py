import pytest

from cara.audio import AudioFormat
from cara.voice.wake_word import WakeWord, WakeWordSettings
from cara.voice.wake_word.switchable import create_detector

_SILENT_FRAME = bytes(2 * 1280)


@pytest.mark.parametrize("wake_word", list(WakeWord))
async def test_every_wake_word_loads_its_model_and_scores_audio(
    wake_word: WakeWord,
) -> None:
    detector = create_detector(WakeWordSettings(wake_word=wake_word))

    score = await detector.detect(_SILENT_FRAME, AudioFormat())

    assert detector.wake_word is wake_word
    assert score is None

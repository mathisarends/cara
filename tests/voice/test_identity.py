from unittest.mock import Mock

import pytest

from cara.voice.identity import SpeechSample, VoiceIdSettings, VoiceProfile
from cara.voice.speech_detection import VoiceActivityDetector


def test_profile_uses_normalized_samples_and_rejects_an_unfamiliar_voice(tmp_path):
    reference = [1.0, 0.0] + [0.0] * 254
    other = [0.0, 1.0] + [0.0] * 254
    louder = [100.0, 0.0] + [0.0] * 254
    profile = VoiceProfile.enroll([reference, louder, other])
    profile.save(tmp_path)

    stored = VoiceProfile.load(tmp_path)
    settings = VoiceIdSettings(name="Alex", threshold=0.8)
    identify = stored.verifier(
        settings, lambda pcm: reference if pcm == b"a" else other
    )
    assert identify(b"a") == "Alex"
    assert identify(b"b") is None
    assert stored.similarity(other) == pytest.approx(1 / 5**0.5)
    with pytest.raises(FileExistsError):
        profile.save(tmp_path)


@pytest.mark.parametrize("value", [0.0, float("nan"), float("inf")])
def test_invalid_embeddings_cannot_produce_a_match(value):
    with pytest.raises(ValueError, match="Invalid voice embedding"):
        VoiceProfile([value] * 256)


def test_a_pause_discards_short_speech_instead_of_joining_two_speakers():
    detector = Mock(spec=VoiceActivityDetector)
    detector.sample_rate = 16_000
    detector.window_samples = 512
    detector.speech_probability.side_effect = lambda data: float(any(data))
    sample = SpeechSample(detector)
    first = b"a" * 1024 * 30
    second = b"b" * 1024 * 47

    assert sample.add(first) is None
    assert sample.add(bytes(1024 * 20)) is None
    assert sample.add(second[:-1]) is None
    assert sample.add(second[-1:]) == second

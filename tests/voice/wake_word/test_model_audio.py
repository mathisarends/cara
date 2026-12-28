import numpy as np
import pytest

from cara.audio import AudioFormat
from cara.voice.wake_word.model_audio import ModelAudioConverter


def _pcm(samples: np.ndarray) -> bytes:
    return samples.astype("<i2").tobytes()


def test_model_format_audio_passes_through_unchanged() -> None:
    samples = np.array([0, 1, -1, 12_345, -32_768, 32_767], dtype=np.int16)
    converter = ModelAudioConverter(AudioFormat(sample_rate=16_000, channels=1))

    converted = converter.convert(_pcm(samples))

    assert converted.tolist() == samples.tolist()


def test_stereo_48_khz_becomes_the_mean_of_every_third_sample_pair() -> None:
    left = np.arange(0, 600, 10)
    right = left + 100
    stereo = np.stack((left, right), axis=1).reshape(-1)
    converter = ModelAudioConverter(AudioFormat(sample_rate=48_000, channels=2))

    converted = converter.convert(_pcm(stereo))

    assert converted.tolist() == (left[::3] + 50).tolist()


@pytest.mark.parametrize("sample_rate", [8_000, 44_100, 48_000])
def test_frame_boundaries_do_not_change_the_samples(
    sample_rate: int,
) -> None:
    rng = np.random.default_rng(7)
    pcm = _pcm(rng.integers(-20_000, 20_000, size=4_410))
    audio_format = AudioFormat(sample_rate=sample_rate, channels=1)
    whole = ModelAudioConverter(audio_format).convert(pcm)
    converter = ModelAudioConverter(audio_format)

    pieces = [
        converter.convert(pcm[start : start + 882]) for start in range(0, 8820, 882)
    ]

    assert np.concatenate(pieces).tolist() == whole.tolist()

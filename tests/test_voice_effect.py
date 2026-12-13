from itertools import pairwise

import numpy as np

from cara.speech.voice_effect import MetallicVoice

SAMPLE_RATE = 24_000
# The layer resonates at 300 Hz, which at 24 kHz puts an echo every 80 samples.
PERIOD = 80


def _pcm(samples: list[int]) -> bytes:
    return np.array(samples, dtype="<i2").tobytes()


def _samples(pcm: bytes) -> list[int]:
    return np.frombuffer(pcm, dtype="<i2").tolist()


def test_echoes_follow_a_sound_at_the_resonance_period() -> None:
    metallic_voice = MetallicVoice(SAMPLE_RATE)
    click = _pcm([10_000] + [0] * (3 * PERIOD - 1))

    heard = _samples(metallic_voice.apply(click))

    echoes = heard[::PERIOD]
    assert echoes[0] > echoes[1] > echoes[2] > 0
    assert sum(sample != 0 for sample in heard) == 3


def test_chunk_borders_leave_no_trace_in_the_speech() -> None:
    ramp = [(index * 37) % 20_000 - 10_000 for index in range(2_000)]
    speech = _pcm(ramp)
    whole = MetallicVoice(SAMPLE_RATE).apply(speech)

    chunked_voice = MetallicVoice(SAMPLE_RATE)
    # Chunks shorter than an echo, and borders in the middle of a sample.
    borders = [0, 7, 8, 301, 1_500, len(speech)]
    chunks = [
        chunked_voice.apply(speech[start:end]) for start, end in pairwise(borders)
    ]

    assert b"".join(chunks) == whole


def test_loud_speech_is_limited_instead_of_wrapping_around() -> None:
    metallic_voice = MetallicVoice(SAMPLE_RATE)
    full_scale = _pcm([32_767] * (6 * PERIOD))

    heard = _samples(metallic_voice.apply(full_scale))

    assert heard[-1] == 32_767
    assert min(heard) > 0

import math
from collections.abc import Callable
from enum import StrEnum

import numpy as np

_RESONANCE_HZ = 300
_LAYER_LOUDNESS = 0.4
_ECHO_COUNT = 5
_ECHO_DECAY = 0.6


class VoiceEffect(StrEnum):
    METALLIC = "metallic"


def voice_filter(
    effect: VoiceEffect | None, sample_rate: int
) -> Callable[[bytes], bytes]:
    if effect is VoiceEffect.METALLIC:
        return MetallicVoice(sample_rate).apply
    return bytes


class MetallicVoice:
    def __init__(self, sample_rate: int) -> None:
        self._period = max(1, round(sample_rate / _RESONANCE_HZ))
        self._echo_gains = tuple(
            _LAYER_LOUDNESS * _ECHO_DECAY**echo for echo in range(1, _ECHO_COUNT + 1)
        )
        echo_power = sum(gain * gain for gain in self._echo_gains)
        self._loudness_compensation = 1 / math.sqrt(1 + echo_power)
        self._tail = np.zeros(_ECHO_COUNT * self._period, dtype=np.float32)
        self._half_sample = b""

    def apply(self, pcm: bytes) -> bytes:
        data = self._half_sample + pcm
        aligned = len(data) - len(data) % 2
        self._half_sample = data[aligned:]
        speech = np.frombuffer(data, dtype="<i2", count=aligned // 2).astype(np.float32)
        heard = np.concatenate((self._tail, speech))
        mixed = speech.copy()
        for echo, gain in enumerate(self._echo_gains, start=1):
            start = len(self._tail) - echo * self._period
            mixed += gain * heard[start : start + len(speech)]
        self._tail = heard[-len(self._tail) :]
        mixed *= self._loudness_compensation
        return np.clip(np.rint(mixed), -32768, 32767).astype("<i2").tobytes()

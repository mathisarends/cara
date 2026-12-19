import math
from enum import StrEnum

import numpy as np

# The pitch the metallic layer hums at and how loud it is against the voice.
# Well above the pitch of a voice it sounds thin and metallic; at the pitch of
# the voice it would flatten the melody of the speech instead.
_RESONANCE_HZ = 300
_LAYER_LOUDNESS = 0.4
# How many echoes follow each sound and how much quieter each one is than the
# one before. More or louder echoes ring on like a pipe and blur the words.
_ECHO_COUNT = 5
_ECHO_DECAY = 0.6


class VoiceEffect(StrEnum):
    """A sound laid over Cara's synthesized voice."""

    # A thin metallic layer under the voice, like a ship's computer.
    METALLIC = "metallic"


class MetallicVoice:
    """Lays a thin metallic layer under a stream of mono PCM16 speech.

    Every sound is followed by a few decaying echoes, one period of the
    resonance apart, which is a comb filter: it lifts that pitch and its
    overtones out of whatever is spoken. The echoes only look back, so the
    effect adds no delay; a chunk comes out as long as it went in. One instance
    remembers the end of the speech so far and therefore serves one stream.
    """

    def __init__(self, sample_rate: int) -> None:
        self._period = max(1, round(sample_rate / _RESONANCE_HZ))
        self._echo_gains = tuple(
            _LAYER_LOUDNESS * _ECHO_DECAY**echo for echo in range(1, _ECHO_COUNT + 1)
        )
        # Keeps the voice about as loud as without the layer.
        echo_power = sum(gain * gain for gain in self._echo_gains)
        self._loudness_compensation = 1 / math.sqrt(1 + echo_power)
        self._tail = np.zeros(_ECHO_COUNT * self._period, dtype=np.float32)
        # A chunk may end in the middle of a sample.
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
        # Loud passages that the layer lifts past full scale would wrap around.
        return np.clip(np.rint(mixed), -32768, 32767).astype("<i2").tobytes()

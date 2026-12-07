import math

import numpy as np


class PcmResampler:
    """Converts mono PCM16 to another sample rate while it streams.

    It remembers the end of each chunk, so the next one continues it without
    a seam.
    """

    def __init__(self, source_rate: int, target_rate: int) -> None:
        divisor = math.gcd(source_rate, target_rate)
        self._up = target_rate // divisor
        self._down = source_rate // divisor
        self._phases = _lowpass_phases(self._up, self._down)
        self._history = np.zeros(_TAPS_PER_PHASE - 1)
        self._received = 0
        self._next_output = 0

    def convert(self, pcm: bytes) -> bytes:
        samples = np.frombuffer(pcm, dtype="<i2").astype(np.float64)
        buffer = np.concatenate((self._history, samples))
        # The input sample that buffer[0] holds.
        first = self._received - (_TAPS_PER_PHASE - 1)
        self._received += len(samples)
        self._history = buffer[-(_TAPS_PER_PHASE - 1) :]
        # Every output whose newest input sample has arrived.
        end = -(-self._received * self._up // self._down)
        outputs = np.arange(self._next_output, end)
        self._next_output = end
        positions = outputs * self._down
        newest = positions // self._up - first
        taps = newest[:, None] - np.arange(_TAPS_PER_PHASE)[None, :]
        weights = self._phases[positions % self._up]
        resampled = np.sum(buffer[taps] * weights, axis=1)
        clipped = np.clip(np.round(resampled), -32768, 32767)
        return clipped.astype("<i2").tobytes()


# Filter taps for each output phase; more taps keep more of the speech band
# and let less of the mirrored band through.
_TAPS_PER_PHASE = 24
# Where the filter starts to cut, as a share of the lower Nyquist frequency.
_CUTOFF_SHARE = 0.9


def _lowpass_phases(up: int, down: int) -> np.ndarray:
    """A windowed-sinc lowpass split into one row of taps per output phase."""
    length = up * _TAPS_PER_PHASE
    # Cycles per sample at the upsampled rate.
    cutoff = _CUTOFF_SHARE / (2 * max(up, down))
    offsets = np.arange(length) - (length - 1) / 2
    taps = 2 * cutoff * np.sinc(2 * cutoff * offsets) * np.hamming(length)
    # Upsampling spreads each sample's energy over up samples.
    taps *= up / taps.sum()
    return taps.reshape(_TAPS_PER_PHASE, up).T

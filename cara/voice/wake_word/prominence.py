from collections.abc import Iterable

import numpy as np

_FULL_SCALE = 32768.0
_SPEECH_SHARE = 0.2
_NOISE_QUANTILE = 0.2
_QUIETEST_NOISE_DBFS = -60.0


def prominence_db(chunks: Iterable[bytes]) -> float:
    powers = [_power(chunk) for chunk in chunks if chunk]
    if not powers:
        return 0.0
    loudest = np.sort(powers)[-max(1, round(len(powers) * _SPEECH_SHARE)) :]
    noise_dbfs = _decibels(float(np.quantile(powers, _NOISE_QUANTILE)))
    speech_dbfs = _decibels(float(np.mean(loudest)))
    return max(0.0, speech_dbfs - max(noise_dbfs, _QUIETEST_NOISE_DBFS))


def _power(chunk: bytes) -> float:
    samples = np.frombuffer(chunk, dtype="<i2").astype(np.float64) / _FULL_SCALE
    return float(np.mean(samples**2))


def _decibels(power: float) -> float:
    return 10.0 * float(np.log10(max(power, 1e-12)))

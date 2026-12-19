import logging
import math
from dataclasses import dataclass

import numpy as np

from cara.audio import EchoPresence

from .reference import PlaybackReference

logger = logging.getLogger(__name__)

_INT16_PEAK = 32_768.0
_SILENCE_DBFS = -120.0
_EPSILON = 1e-12
# A held lock that still explains this much of the microphone needs no
# second opinion, even while a second talker blurs the direct path.
_TRUSTED_LOCK_CORRELATION = 0.5
# A match elsewhere has to beat the held lock by this much before it is
# examined: speech resembles its own neighbouring syllables.
_CHALLENGE_MARGIN = 0.15
# How far the direct path has to stand out of the whitened correlation.
# Playback in a room measures 6 to 20 here. Another voice usually stays
# below, which is why a single window never moves a lock on its own.
_MIN_DIRECT_PATH_SHARPNESS = 6.0
# The band in which a small loudspeaker and a voice both carry energy.
_DIRECT_PATH_BAND_HZ = (200.0, 3_800.0)
# The lock still counts as confirmed while the held delay is this strong
# relative to the strongest arrival, so two comparable reflections cannot
# take turns moving the reference.
_HELD_PATH_MIN_PEAK_SHARE = 0.7
# Clock drift below this is left to the adaptive filter.
_SAME_PATH_TOLERANCE_SECONDS = 0.002
# Sightings older than this many windows describe a different moment.
_SIGHTING_EXPIRES_AFTER_WINDOWS = 4
# A lock earns trust by being found again. One that never is, within this
# time, was another sound that happened to resemble the playback.
_PROVEN_AFTER_CONFIRMATIONS = 3
_PROBATION_SECONDS = 1.0


@dataclass(frozen=True, slots=True)
class _DirectPath:
    """Where the loudspeaker's direct sound arrives in the reference."""

    start: int
    held: bool


@dataclass(frozen=True, slots=True)
class _Sighting:
    """A direct path one window found, not yet believed."""

    captured_samples: int
    offset: int


@dataclass(frozen=True, slots=True)
class _Support:
    """What earlier windows say about a direct path this window found."""

    repeated: bool
    independent: bool


class ReferenceAligner(EchoPresence):
    """Finds which known playback samples are present in microphone audio.

    The delay between the reference and the microphone belongs to the room
    and the output device, not to a window of audio. It is measured once per
    playback and then held; it only moves when the direct path itself turns
    up somewhere else, as after a stalled or buffering output.
    """

    def __init__(
        self,
        reference: PlaybackReference,
        *,
        window_seconds: float = 0.16,
        interval_seconds: float = 0.08,
        tracking_seconds: float = 0.06,
        filter_headroom_seconds: float = 0.02,
        min_correlation: float = 0.25,
        min_level_dbfs: float = -50.0,
        analysis_sample_rate: int = 8_000,
    ) -> None:
        sample_rate = reference.sample_rate
        if window_seconds <= 0:
            raise ValueError("window_seconds must be positive")
        if interval_seconds <= 0:
            raise ValueError("interval_seconds must be positive")
        if tracking_seconds < 0:
            raise ValueError("tracking_seconds must not be negative")
        if filter_headroom_seconds < 0:
            raise ValueError("filter_headroom_seconds must not be negative")
        if not 0 < min_correlation <= 1:
            raise ValueError("min_correlation must be within (0, 1]")
        if analysis_sample_rate <= 0 or sample_rate % analysis_sample_rate:
            raise ValueError(
                "analysis_sample_rate must divide the reference sample rate"
            )

        self._reference = reference
        self._sample_rate = sample_rate
        self._window_samples = max(1, round(window_seconds * sample_rate))
        self._interval_samples = round(interval_seconds * sample_rate)
        self._tracking_samples = round(tracking_seconds * sample_rate)
        self._filter_headroom_samples = round(filter_headroom_seconds * sample_rate)
        self._same_path_samples = max(
            1, round(_SAME_PATH_TOLERANCE_SECONDS * sample_rate)
        )
        self._probation_measurements = max(
            1, round(_PROBATION_SECONDS / interval_seconds)
        )
        self._min_correlation = min_correlation
        self._min_level_dbfs = min_level_dbfs
        self._decimation = sample_rate // analysis_sample_rate
        self._shifts = 0
        self._reset_for(-1)

    @property
    def is_aligned(self) -> bool:
        return self._next_reference_sample is not None

    @property
    def shifts(self) -> int:
        """How often an established lock moved or turned out to be wrong.

        What a filter learned against the reference before such a shift no
        longer describes the echo.
        """
        return self._shifts

    @property
    def echo_confidence(self) -> float:
        """How much of the recent microphone audio is our own playback, in 0..1.

        The normalized correlation peak between the microphone window and the
        reference where the playback is known to be. Near 1 the window is
        almost purely echo; the more unrelated sound the room adds, the
        further it falls. Before the playback has been located it stays at 0
        until two windows in a row find the same direct path, because one
        window of speech resembles some syllable of the playback too easily.
        """
        return self._echo_confidence

    def reset(self) -> None:
        self._reset_for(-1)

    def residual_echo_confidence(self, cleaned: bytes) -> float:
        """Check whether audible sound after cancellation still matches playback."""
        if self._next_reference_sample is None:
            return self._echo_confidence
        self._residual_history = np.concatenate(
            (self._residual_history, _decode(cleaned))
        )[-self._window_samples :]
        if _level_dbfs(self._residual_history) < self._min_level_dbfs:
            return self._echo_confidence

        # AEC introduces a short processing delay and later room reflections
        # can survive it. Search around the acoustic match for that leakage.
        width = self._residual_history.size
        radius = self._tracking_samples
        start = self._next_reference_sample - self._lead_samples - width - radius
        reference = _decode(self._reference.read(start, width + 2 * radius))
        match = _locate(reference, self._residual_history, self._decimation, start)
        return min(self._echo_confidence, match[1]) if match is not None else 0.0

    def read(self, near_end: bytes) -> bytes:
        generation = self._reference.generation
        if generation != self._generation:
            self._reset_for(generation)
        if not self._reference.has_recent_playback:
            if self._near_history.size:
                self._reset_for(generation)
            return bytes(len(near_end))
        near = _decode(near_end)
        self._captured_samples += near.size

        predicted_start = self._next_reference_sample
        if predicted_start is not None:
            self._next_reference_sample = predicted_start + near.size

        self._near_history = np.concatenate((self._near_history, near))[
            -self._window_samples :
        ]
        self._samples_since_search += near.size
        measured_start = self._measure()
        if measured_start is not None:
            current_start = measured_start + self._near_history.size - near.size
            self._next_reference_sample = measured_start + self._near_history.size
        elif self._next_reference_sample is None:
            current_start = None
        else:
            current_start = predicted_start

        if current_start is None:
            return bytes(len(near_end))
        return self._reference.read(current_start, near.size)

    def _reset_for(self, generation: int) -> None:
        self._generation = generation
        self._near_history = np.zeros(0, dtype=np.float64)
        self._samples_since_search = 0
        self._next_reference_sample: int | None = None
        self._lead_samples = self._filter_headroom_samples
        self._sightings: list[_Sighting] = []
        self._confirmations = 0
        self._unconfirmed = 0
        self._captured_samples = 0
        self._echo_confidence = 0.0
        self._residual_history = np.zeros(0)

    def _measure(self) -> int | None:
        if self._near_history.size < self._window_samples:
            return None
        if self._samples_since_search < self._interval_samples:
            return None
        self._samples_since_search = 0
        self._echo_confidence = 0.0
        if _level_dbfs(self._near_history) < self._min_level_dbfs:
            return None

        snapshot = self._reference.snapshot()
        reference = _decode(snapshot.pcm)
        if _level_dbfs(reference) < self._min_level_dbfs:
            return None
        first_sample = snapshot.first_sample
        from_the_start = first_sample == 0
        if from_the_start:
            # The loudspeaker was silent before the playback began. Saying so
            # lets a window that is still half silence find its place.
            silence_before_playback = np.zeros(self._window_samples)
            reference = np.concatenate((silence_before_playback, reference))
            first_sample = -self._window_samples

        predicted = self._next_reference_sample
        if predicted is None:
            return self._acquire(reference, first_sample, from_the_start)
        return self._hold_or_move(reference, first_sample, predicted)

    def _acquire(
        self, reference: np.ndarray, first_sample: int, from_the_start: bool
    ) -> int | None:
        match = _locate(reference, self._near_history, self._decimation, first_sample)
        if match is None:
            return None
        start, correlation = match
        if correlation < self._min_correlation:
            return None
        direct = self._direct_path(
            reference, first_sample, start, 2 * self._tracking_samples, None
        )
        if direct is None:
            return None
        support = self._support(direct.start)
        # The first sound after the playback started is the playback: there
        # is little else in so short a history to mistake it for. Later on,
        # a talking user resembles some syllable of it often enough.
        opening = from_the_start and direct.start < self._window_samples
        if not opening and not support.independent:
            if support.repeated:
                self._echo_confidence = correlation
            return None
        self._echo_confidence = correlation
        logger.info("AEC reference acquired (correlation=%.2f)", correlation)
        return self._lock(direct.start, reference.size, first_sample)

    def _hold_or_move(
        self, reference: np.ndarray, first_sample: int, predicted: int
    ) -> int | None:
        """Hold the lock, or move it once the playback provably went elsewhere.

        Re-deriving the delay from every window moves the reference by a
        pitch period whenever a neighbouring peak happens to win, and no
        adaptive filter converges on a reference that keeps moving.
        """
        held_start = predicted - self._near_history.size - self._lead_samples
        self._echo_confidence = self._tracked_correlation(
            reference, first_sample, held_start
        )
        nearby = self._direct_path(
            reference, first_sample, held_start, self._tracking_samples, held_start
        )
        if nearby is not None and nearby.held:
            self._sightings.clear()
            self._confirmations += 1
            self._unconfirmed = 0
            return None
        measured = self._relocation(reference, first_sample, nearby)
        if measured is None:
            self._doubt()
        return measured

    def _relocation(
        self, reference: np.ndarray, first_sample: int, nearby: _DirectPath | None
    ) -> int | None:
        if nearby is not None:
            # A stalled output or a drifting clock shifted the playback a
            # little. Follow it so the filter keeps its taps.
            return self._move(nearby.start, reference.size, first_sample)
        if self._echo_confidence >= _TRUSTED_LOCK_CORRELATION:
            return None

        match = _locate(reference, self._near_history, self._decimation, first_sample)
        if match is None:
            return None
        start, correlation = match
        if correlation < max(
            self._min_correlation, self._echo_confidence + _CHALLENGE_MARGIN
        ):
            return None
        elsewhere = self._direct_path(
            reference, first_sample, start, 2 * self._tracking_samples, None
        )
        if elsewhere is None:
            return None
        return self._move(elsewhere.start, reference.size, first_sample)

    def _doubt(self) -> None:
        """Give up a lock that was never found again after it was taken."""
        if self._confirmations >= _PROVEN_AFTER_CONFIRMATIONS:
            return
        self._unconfirmed += 1
        if self._unconfirmed < self._probation_measurements:
            return
        logger.info("AEC reference dropped: the playback never matched again")
        self._next_reference_sample = None
        self._sightings.clear()
        self._shifts += 1

    def _move(
        self, direct_start: int, reference_size: int, first_sample: int
    ) -> int | None:
        if not self._support(direct_start).independent:
            return None
        logger.info("AEC reference moved to sample %d", direct_start)
        self._shifts += 1
        return self._lock(direct_start, reference_size, first_sample)

    def _lock(self, direct_start: int, reference_size: int, first_sample: int) -> int:
        # Put the direct path inside the adaptive filter's causal tail. The
        # reference therefore leads the microphone echo slightly. A local
        # output can have less latency than the requested headroom, and
        # leading beyond the latest render sample would feed zeros into the
        # adaptive filter at the end of every capture chunk.
        last_start = first_sample + reference_size - self._near_history.size
        measured = min(direct_start + self._filter_headroom_samples, last_start)
        self._lead_samples = measured - direct_start
        self._sightings.clear()
        self._confirmations = 0
        self._unconfirmed = 0
        return measured

    def _support(self, direct_start: int) -> _Support:
        """Compare a direct path with what earlier windows found, then note it.

        Two windows that overlap share the syllable that fooled the first
        one. Only a window with entirely new audio is a second witness.
        """
        offset = direct_start + self._near_history.size - self._captured_samples
        horizon = (
            self._captured_samples
            - _SIGHTING_EXPIRES_AFTER_WINDOWS * self._window_samples
        )
        agreeing = [
            sighting
            for sighting in self._sightings
            if sighting.captured_samples >= horizon
            and abs(sighting.offset - offset) <= self._same_path_samples
        ]
        independent = any(
            self._captured_samples - sighting.captured_samples >= self._window_samples
            for sighting in agreeing
        )
        support = _Support(repeated=bool(agreeing), independent=independent)
        sighting = _Sighting(self._captured_samples, offset)
        self._sightings = [
            earlier
            for earlier in self._sightings
            if earlier.captured_samples >= horizon
        ]
        self._sightings.append(sighting)
        return support

    def _tracked_correlation(
        self, reference: np.ndarray, first_sample: int, held_start: int
    ) -> float:
        """How much of the microphone the playback explains where the lock holds."""
        lower = max(held_start - self._tracking_samples, first_sample)
        upper = min(
            held_start + self._tracking_samples + self._near_history.size,
            first_sample + reference.size,
        )
        match = _locate(
            reference[lower - first_sample : upper - first_sample],
            self._near_history,
            self._decimation,
            lower,
        )
        return match[1] if match is not None else 0.0

    def _direct_path(
        self,
        reference: np.ndarray,
        first_sample: int,
        center: int,
        radius: int,
        held_start: int | None,
    ) -> _DirectPath | None:
        """Find the loudspeaker's direct sound near ``center``, if it is there.

        Plain correlation peaks wherever voiced speech repeats: on room
        reflections as readily as on the direct sound, and on another voice
        with a similar pitch. Whitening the spectrum first leaves the phase,
        and only a real acoustic path delays every frequency by the same
        amount. Its strongest arrival is the direct sound.
        """
        size = self._near_history.size
        lower = max(center - radius, first_sample)
        upper = min(center + radius + size, first_sample + reference.size)
        lags = upper - lower - size + 1
        if lags < 1:
            return None
        segment = reference[lower - first_sample : upper - first_sample]
        fft_size = 1 << (segment.size + size - 1).bit_length()
        cross = np.fft.rfft(segment, fft_size) * np.conj(
            np.fft.rfft(self._near_history, fft_size)
        )
        magnitude = np.abs(cross)
        frequencies = np.fft.rfftfreq(fft_size, 1 / self._sample_rate)
        low, high = _DIRECT_PATH_BAND_HZ
        band = (
            (frequencies >= low)
            & (frequencies <= min(high, 0.45 * self._sample_rate))
            & (magnitude > _EPSILON)
        )
        if not band.any():
            return None
        whitened = np.zeros_like(cross)
        whitened[band] = cross[band] / magnitude[band]
        # Only these lags compare the whole window with the reference.
        arrivals = np.abs(np.fft.irfft(whitened, fft_size))[:lags]
        floor = float(np.sqrt(np.mean(np.square(arrivals))))
        lag = int(np.argmax(arrivals))
        peak = float(arrivals[lag])
        if peak < _MIN_DIRECT_PATH_SHARPNESS * floor:
            return None
        if held_start is None:
            return _DirectPath(lower + lag, held=False)
        held_lag = held_start - lower
        around = arrivals[
            max(0, held_lag - self._same_path_samples) : held_lag
            + self._same_path_samples
            + 1
        ]
        held = (
            around.size > 0
            and float(np.max(around)) >= _HELD_PATH_MIN_PEAK_SHARE * peak
        )
        return _DirectPath(lower + lag, held=held)


def _locate(
    reference: np.ndarray,
    near: np.ndarray,
    decimation: int,
    first_sample: int,
) -> tuple[int, float] | None:
    if reference.size < near.size:
        return None
    if decimation == 1 or near.size < 2 * decimation:
        lag, correlation = _best_match(reference, near)
        return first_sample + lag, correlation
    # Average before decimation so odd-sample delays survive the coarse search.
    # Refine at the capture rate to avoid shifting the adaptive filter's taps.
    coarse_lag, _ = _best_match(
        _downsample(reference, decimation), _downsample(near, decimation)
    )
    center = coarse_lag * decimation
    lower = max(0, center - decimation)
    upper = min(reference.size, center + decimation + near.size)
    lag, correlation = _best_match(reference[lower:upper], near)
    return first_sample + lower + lag, correlation


def _downsample(samples: np.ndarray, factor: int) -> np.ndarray:
    usable = samples.size - samples.size % factor
    return samples[:usable].reshape(-1, factor).mean(axis=1)


def _best_match(reference: np.ndarray, near: np.ndarray) -> tuple[int, float]:
    near = near - np.mean(near)
    positions = reference.size - near.size + 1
    size = 1 << (reference.size + near.size - 1).bit_length()
    spectrum = np.fft.rfft(reference, size) * np.conj(np.fft.rfft(near, size))
    correlation = np.fft.irfft(spectrum, size)[:positions]
    # Remove each candidate window's DC and ignore flat windows. A long
    # silent section otherwise amplifies FFT round-off into a false lock.
    energy = (
        _sliding_sum(reference**2, near.size)
        - _sliding_sum(reference, near.size) ** 2 / near.size
    )
    scale = np.sqrt(np.maximum(0, energy) * (near @ near))
    normalized = np.divide(
        np.abs(correlation), scale, out=np.zeros_like(scale), where=scale > _EPSILON
    )
    lag = int(np.argmax(normalized))
    return lag, min(1.0, float(normalized[lag]))


def _sliding_sum(samples: np.ndarray, width: int) -> np.ndarray:
    cumulative = np.concatenate(([0.0], np.cumsum(samples)))
    return cumulative[width:] - cumulative[:-width]


def _decode(pcm: bytes) -> np.ndarray:
    return np.frombuffer(pcm, dtype="<i2").astype(np.float64) / _INT16_PEAK


def _level_dbfs(samples: np.ndarray) -> float:
    if samples.size == 0:
        return _SILENCE_DBFS
    rms = float(np.sqrt(np.mean(np.square(samples))))
    if rms <= 0:
        return _SILENCE_DBFS
    return 20 * math.log10(rms)

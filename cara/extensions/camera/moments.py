from dataclasses import dataclass

import cv2
import numpy as np

from .frames import Frame, decode_jpeg, encode_jpeg

# Frames are compared small and blurred, where a webcam's sensor noise fades.
_NOISE_HIDING_SIZE = (160, 90)
_CHANGED_PIXEL_BRIGHTNESS = 24
"""Difference in brightness from which a thumbnail pixel counts as changed."""
_DIFFERENT_MOMENT_SHARE = 0.01
"""Share of changed pixels from which two frames show different moments."""
_MEAN_BRIGHTNESS = 128
_MAX_CANDIDATES = 32


@dataclass(frozen=True, slots=True, eq=False)
class Moment:
    """A frame of a recording at full resolution and when it was recorded."""

    seconds: float
    jpeg: bytes

    def frame(self) -> Frame:
        return decode_jpeg(self.jpeg)


@dataclass(frozen=True, slots=True, eq=False)
class _Candidate:
    moment: Moment
    thumbnail: np.ndarray


@dataclass(frozen=True, slots=True, eq=False)
class _SampledFrame:
    seconds: float
    frame: Frame
    thumbnail: np.ndarray


class MomentCollector:
    """Keep the frames of a recording that show something new, in bounded memory.

    Every frame is compared with the last one kept and kept only when it differs
    visibly. Beyond ``max_candidates`` the kept frame most like its neighbours is
    dropped, so memory stays the same however long things move.
    """

    def __init__(self, max_candidates: int = _MAX_CANDIDATES) -> None:
        self._max_candidates = max_candidates
        self._candidates: list[_Candidate] = []
        self._last: _SampledFrame | None = None

    @property
    def last_frame(self) -> Frame | None:
        """The frame offered most recently, kept or not."""
        if self._last is None:
            return None
        return self._last.frame

    def offer(self, seconds: float, frame: Frame) -> None:
        thumbnail = _thumbnail(frame)
        self._last = _SampledFrame(seconds, frame, thumbnail)
        if self._candidates and not _differs(thumbnail, self._candidates[-1].thumbnail):
            return
        self._candidates.append(_candidate(seconds, frame, thumbnail))
        if len(self._candidates) > self._max_candidates:
            self._drop_least_novel()

    def moments(self, limit: int) -> list[Moment]:
        """At most ``limit`` moments: the first, the last, then those most unlike.

        Each further moment is the one least like any already chosen, so an
        object shown once is kept before another frame of an ongoing movement.
        Moments that look like one already chosen are left out.
        """
        candidates = list(self._candidates)
        if self._last is not None and candidates:
            last = self._last
            if _differs(last.thumbnail, candidates[-1].thumbnail):
                candidates.append(_candidate(last.seconds, last.frame, last.thumbnail))
        if len(candidates) <= 1:
            return [candidate.moment for candidate in candidates]
        chosen = [0, len(candidates) - 1]
        while len(chosen) < limit:
            rest = [index for index in range(len(candidates)) if index not in chosen]
            if not rest:
                break
            novelties = {index: _novelty(candidates, index, chosen) for index in rest}
            most_novel = max(rest, key=novelties.__getitem__)
            if novelties[most_novel] < _DIFFERENT_MOMENT_SHARE:
                break
            chosen.append(most_novel)
        return [candidates[index].moment for index in sorted(chosen)]

    def _drop_least_novel(self) -> None:
        # The first and the newest frame stay: the start and the reference
        # that the next frame is compared with.
        between_first_and_newest = range(1, len(self._candidates) - 1)
        least_novel = min(between_first_and_newest, key=self._neighbour_change)
        del self._candidates[least_novel]

    def _neighbour_change(self, index: int) -> float:
        thumbnail = self._candidates[index].thumbnail
        before = self._candidates[index - 1].thumbnail
        after = self._candidates[index + 1].thumbnail
        return min(_changed(thumbnail, before), _changed(thumbnail, after))


def _candidate(seconds: float, frame: Frame, thumbnail: np.ndarray) -> _Candidate:
    jpeg = encode_jpeg(frame)
    moment = Moment(seconds, jpeg)
    return _Candidate(moment, thumbnail)


def _thumbnail(frame: Frame) -> np.ndarray:
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    small = cv2.resize(gray, _NOISE_HIDING_SIZE, interpolation=cv2.INTER_AREA)
    blurred = cv2.GaussianBlur(small, (5, 5), 0)
    # Auto exposure brightens or darkens the whole picture, most of all in the
    # first second; at one mean brightness only what changed in place counts.
    exposure_correction = _MEAN_BRIGHTNESS / max(float(blurred.mean()), 1.0)
    return cv2.convertScaleAbs(blurred, alpha=exposure_correction)


def _differs(thumbnail: np.ndarray, other: np.ndarray) -> bool:
    return _changed(thumbnail, other) >= _DIFFERENT_MOMENT_SHARE


def _changed(thumbnail: np.ndarray, other: np.ndarray) -> float:
    """The share of pixels that differ visibly between two thumbnails."""
    return float((cv2.absdiff(thumbnail, other) > _CHANGED_PIXEL_BRIGHTNESS).mean())


def _novelty(candidates: list[_Candidate], index: int, chosen: list[int]) -> float:
    """How much a candidate differs from the most similar chosen one."""
    thumbnail = candidates[index].thumbnail
    return min(_changed(thumbnail, candidates[other].thumbnail) for other in chosen)

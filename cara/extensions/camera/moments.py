from dataclasses import dataclass

import cv2
import numpy as np

from .frames import Frame, decode_jpeg, encode_jpeg

_NOISE_HIDING_SIZE = (160, 90)
_CHANGED_PIXEL_BRIGHTNESS = 24
_DIFFERENT_MOMENT_SHARE = 0.01
_MEAN_BRIGHTNESS = 128
_MAX_CANDIDATES = 32


@dataclass(frozen=True, slots=True, eq=False)
class Moment:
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
    def __init__(self, max_candidates: int = _MAX_CANDIDATES) -> None:
        self._max_candidates = max_candidates
        self._candidates: list[_Candidate] = []
        self._last: _SampledFrame | None = None

    @property
    def last_frame(self) -> Frame | None:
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
    exposure_correction = _MEAN_BRIGHTNESS / max(float(blurred.mean()), 1.0)
    return cv2.convertScaleAbs(blurred, alpha=exposure_correction)


def _differs(thumbnail: np.ndarray, other: np.ndarray) -> bool:
    return _changed(thumbnail, other) >= _DIFFERENT_MOMENT_SHARE


def _changed(thumbnail: np.ndarray, other: np.ndarray) -> float:
    return float((cv2.absdiff(thumbnail, other) > _CHANGED_PIXEL_BRIGHTNESS).mean())


def _novelty(candidates: list[_Candidate], index: int, chosen: list[int]) -> float:
    thumbnail = candidates[index].thumbnail
    return min(_changed(thumbnail, candidates[other].thumbnail) for other in chosen)

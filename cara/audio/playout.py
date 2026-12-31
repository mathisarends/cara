from collections.abc import Iterator
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class PlayoutSpan:
    start: float
    end: float


class PlayoutClock:
    def __init__(self) -> None:
        self._origin: float | None = None
        self._stopped_at: float | None = None
        self._end = 0.0
        self._spans: list[PlayoutSpan] = []

    @property
    def ends_at(self) -> float | None:
        return None if self._origin is None else self._origin + self._end

    def start(self, now: float) -> None:
        if self._origin is None:
            self._origin = now

    def append(self, seconds: float, now: float) -> None:
        start = max(self._end, self._position(now))
        self._end = start + seconds
        span = PlayoutSpan(start, self._end)
        self._spans.append(span)

    def played_seconds(self, now: float) -> float:
        position = self._position(now)
        return sum(
            max(0.0, min(span.end, position) - span.start) for span in self._spans
        )

    def stop(self, now: float) -> None:
        if self._stopped_at is None:
            self._stopped_at = now

    def played_spans(self) -> Iterator[PlayoutSpan]:
        if self._origin is None:
            return
        for span in self._spans:
            start = self._origin + span.start
            end = self._origin + span.end
            if self._stopped_at is not None:
                end = min(end, self._stopped_at)
            if end <= start:
                return
            yield PlayoutSpan(start, end)

    def _position(self, now: float) -> float:
        if self._stopped_at is not None:
            now = min(now, self._stopped_at)
        return 0.0 if self._origin is None else now - self._origin

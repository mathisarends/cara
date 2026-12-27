from dataclasses import dataclass


class PlayoutClock:
    def __init__(self) -> None:
        self._origin: float | None = None
        self._end = 0.0
        self._spans: list[_Span] = []

    @property
    def ends_at(self) -> float | None:
        return None if self._origin is None else self._origin + self._end

    def start(self, now: float) -> None:
        if self._origin is None:
            self._origin = now

    def append(self, seconds: float, now: float) -> None:
        start = max(self._end, self._position(now))
        self._end = start + seconds
        span = _Span(start, self._end)
        self._spans.append(span)

    def played_seconds(self, now: float) -> float:
        position = self._position(now)
        return sum(
            max(0.0, min(span.end, position) - span.start) for span in self._spans
        )

    def _position(self, now: float) -> float:
        return 0.0 if self._origin is None else now - self._origin


@dataclass(frozen=True, slots=True)
class _Span:
    start: float
    end: float

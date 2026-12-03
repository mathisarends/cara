from collections import Counter
from collections.abc import Iterable, Sequence
from datetime import datetime

from .models import Count, ListeningProfile, Play

_TOP_ENTRIES = 10
# The first hour of each part of the day, in local time.
_DAYPARTS = (
    (22, "late evening (22-24)"),
    (18, "evening (18-22)"),
    (14, "afternoon (14-18)"),
    (11, "midday (11-14)"),
    (5, "morning (5-11)"),
    (0, "night (0-5)"),
)
_SATURDAY = 5


def listening_profile(plays: Sequence[Play], since: datetime) -> ListeningProfile:
    """Summarize the user's taste and listening times from archived plays."""
    artists = Counter(play.artists[0] for play in plays if play.artists)
    tracks = Counter(_track_label(play) for play in plays)
    sources = Counter(
        f"{play.source_type} {play.source_name}"
        for play in plays
        if play.source_name is not None
    )
    times: Counter[str] = Counter()
    for play in plays:
        local = play.played_at.astimezone()
        times[_daypart(local.hour)] += 1
        times["weekends" if local.weekday() >= _SATURDAY else "weekdays"] += 1
    seconds = sum(play.duration_seconds or 0 for play in plays)
    return ListeningProfile(
        since=since,
        plays=len(plays),
        listening_hours=round(seconds / 3600, 1),
        top_artists=_top(artists),
        top_tracks=_top(tracks),
        top_sources=_top(sources),
        plays_by_time=_counts(times.most_common()),
    )


def _track_label(play: Play) -> str:
    if not play.artists:
        return play.track
    return f"{play.track} by {', '.join(play.artists)}"


def _daypart(hour: int) -> str:
    return next(name for start, name in _DAYPARTS if hour >= start)


def _top(counter: Counter[str]) -> tuple[Count, ...]:
    return _counts(counter.most_common(_TOP_ENTRIES))


def _counts(entries: Iterable[tuple[str, int]]) -> tuple[Count, ...]:
    return tuple(Count(name, count) for name, count in entries)

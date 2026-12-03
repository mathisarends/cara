from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from datetime import datetime
from statistics import median

from .models import Count, LightChange, ListeningProfile, Play, RoomLighting

_TOP_ENTRIES = 10
_USUAL_HOURS = 3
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


def lighting_profile(changes: Iterable[LightChange]) -> list[RoomLighting]:
    """Summarize when and how each room's lights are used.

    A room counts as switched on when its lights go on after all were off,
    and as switched off when the last one goes off. The first archived state
    of a room is no switch, since nobody knows what it was before.
    """
    by_room: defaultdict[str, list[LightChange]] = defaultdict(list)
    for change in sorted(changes, key=lambda change: change.changed_at):
        by_room[change.room].append(change)
    return [_room_lighting(room, history) for room, history in by_room.items()]


def _room_lighting(room: str, history: list[LightChange]) -> RoomLighting:
    on_hours: Counter[int] = Counter()
    off_hours: Counter[int] = Counter()
    brightness: list[int] = []
    scenes = Counter(change.scene for change in history if change.scene is not None)
    previous: LightChange | None = None
    for change in history:
        hour = change.changed_at.astimezone().hour
        if change.lights_on and change.brightness is not None:
            brightness.append(change.brightness)
        if previous is not None and not previous.lights_on and change.lights_on:
            on_hours[hour] += 1
        if previous is not None and previous.lights_on and not change.lights_on:
            off_hours[hour] += 1
        previous = change
    usual_brightness = round(median(brightness)) if brightness else None
    return RoomLighting(
        room=room,
        times_switched_on=on_hours.total(),
        usual_on_hours=_usual_hours(on_hours),
        usual_off_hours=_usual_hours(off_hours),
        usual_brightness=usual_brightness,
        scenes=_top(scenes),
    )


def _track_label(play: Play) -> str:
    if not play.artists:
        return play.track
    return f"{play.track} by {', '.join(play.artists)}"


def _daypart(hour: int) -> str:
    return next(name for start, name in _DAYPARTS if hour >= start)


def _usual_hours(hours: Counter[int]) -> tuple[int, ...]:
    return tuple(hour for hour, _ in hours.most_common(_USUAL_HOURS))


def _top(counter: Counter[str]) -> tuple[Count, ...]:
    return _counts(counter.most_common(_TOP_ENTRIES))


def _counts(entries: Iterable[tuple[str, int]]) -> tuple[Count, ...]:
    return tuple(Count(name, count) for name, count in entries)

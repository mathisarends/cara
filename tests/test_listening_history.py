import asyncio
from datetime import datetime, timedelta

from cara.extensions.listening_history import ListeningStore
from cara.extensions.listening_history.models import Count, Play
from cara.extensions.listening_history.profiles import listening_profile

MONDAY_EVENING = datetime.fromisoformat("2026-11-30T19:00:00+01:00")
SATURDAY_MORNING = datetime.fromisoformat("2026-12-05T08:00:00+01:00")


def test_polling_the_same_plays_again_archives_each_play_once(tmp_path):
    async def exercise():
        async with ListeningStore(tmp_path / "listening.sqlite3") as listening_store:
            first = await listening_store.add_plays([_play(0), _play(4)])
            overlapping = await listening_store.add_plays([_play(4), _play(8)])
            plays = await listening_store.plays()
        return first, overlapping, plays

    first, overlapping, plays = asyncio.run(exercise())

    assert (first, overlapping) == (2, 1)
    assert [play.played_at for play in plays] == [
        MONDAY_EVENING + timedelta(minutes=minutes) for minutes in (8, 4, 0)
    ]
    assert plays[0].artists == ("Tycho", "Ourro")


def test_listening_profile_ranks_artists_and_sources_and_splits_by_time():
    plays = [
        _play(0),
        _play(4),
        _play(0, at=SATURDAY_MORNING, artists=("Bonobo",), source_name=None),
    ]

    profile = listening_profile(plays, since=MONDAY_EVENING - timedelta(days=1))

    assert profile.plays == 3
    assert profile.top_artists == (Count("Tycho", 2), Count("Bonobo", 1))
    # A source Spotify does not name is left out.
    assert profile.top_sources == (Count("playlist Deep Focus", 2),)
    assert set(profile.plays_by_time) == {
        Count("evening (18-22)", 2),
        Count("weekdays", 2),
        Count("morning (5-11)", 1),
        Count("weekends", 1),
    }
    assert profile.listening_hours == 0.3


def _play(
    minutes: int,
    *,
    at: datetime = MONDAY_EVENING,
    artists: tuple[str, ...] = ("Tycho", "Ourro"),
    source_name: str | None = "Deep Focus",
) -> Play:
    return Play(
        played_at=at + timedelta(minutes=minutes),
        track="A Walk",
        artists=artists,
        album="Dive",
        track_uri=f"spotify:track:{minutes}",
        duration_seconds=315,
        source_type="playlist",
        source_uri="spotify:playlist:focus",
        source_name=source_name,
    )

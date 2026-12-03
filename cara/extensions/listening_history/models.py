from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True, slots=True)
class Play:
    """A track Spotify counted as played, which takes at least 30 seconds."""

    played_at: datetime
    track: str
    # All artists, the primary one first.
    artists: tuple[str, ...]
    album: str | None
    track_uri: str
    duration_seconds: int | None
    # What the track was played from, such as a playlist or an album.
    source_type: str | None = None
    source_uri: str | None = None
    # ``None`` when Spotify does not reveal the name, for example of a
    # playlist made by Spotify.
    source_name: str | None = None


@dataclass(frozen=True, slots=True)
class Count:
    name: str
    count: int


@dataclass(frozen=True, slots=True)
class ListeningProfile:
    since: datetime
    plays: int
    listening_hours: float
    top_artists: tuple[Count, ...]
    top_tracks: tuple[Count, ...]
    # Playlists, albums and other sources the tracks were played from.
    top_sources: tuple[Count, ...]
    # Plays per part of the day and on weekdays versus weekends, in local time.
    plays_by_time: tuple[Count, ...]

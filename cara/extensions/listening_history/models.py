from dataclasses import dataclass
from datetime import datetime

from pydantic import with_config


@with_config(
    json_schema_extra={
        "description": "A track Spotify counted as played, which takes at "
        "least 30 seconds."
    }
)
@dataclass(frozen=True, slots=True)
class Play:
    played_at: datetime
    track: str
    artists: tuple[str, ...]
    album: str | None
    track_uri: str
    duration_seconds: int | None
    source_type: str | None = None
    source_uri: str | None = None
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
    top_sources: tuple[Count, ...]
    plays_by_time: tuple[Count, ...]

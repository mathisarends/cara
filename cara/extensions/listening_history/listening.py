import asyncio
import logging
from datetime import timedelta

from spotifyify import (
    PlayHistory,
    SpotifyAuthError,
    SpotifyClient,
    SpotifyError,
    SpotifyScope,
    Track,
)

from .models import Play
from .store import ListeningStore

logger = logging.getLogger(__name__)

# Spotify keeps its own token cache per profile, apart from other apps.
SPOTIFY_CACHE_PROFILE = "cara"
SPOTIFY_SCOPES = (SpotifyScope.USER_READ_RECENTLY_PLAYED,)
# Spotify returns at most this many recently played tracks.
_RECENTLY_PLAYED_LIMIT = 50
_LIKED_SONGS = "Liked Songs"


class ListeningRecorder:
    """Archive the tracks Spotify reports as recently played, on a fixed interval."""

    def __init__(
        self, listening_store: ListeningStore, poll_interval: timedelta
    ) -> None:
        self._listening_store = listening_store
        self._poll_interval = poll_interval

    async def run(self) -> None:
        """Poll until cancelled; stop early when the user has not signed in."""
        spotify = SpotifyClient(
            scopes=SPOTIFY_SCOPES, cache_profile=SPOTIFY_CACHE_PROFILE
        )
        async with spotify:
            while True:
                try:
                    added = await self._sync(spotify)
                except SpotifyAuthError as error:
                    logger.warning(
                        "Not archiving Spotify plays (%s). Sign in with "
                        "`python -m cara.extensions.listening_history login`.",
                        error,
                    )
                    return
                except SpotifyError:
                    logger.exception("Could not fetch recently played tracks")
                else:
                    if added:
                        logger.info("Archived %d Spotify plays", added)
                await asyncio.sleep(self._poll_interval.total_seconds())

    async def _sync(self, spotify: SpotifyClient) -> int:
        page = await spotify.player.recently_played(limit=_RECENTLY_PLAYED_LIMIT)
        history = [
            item
            for item in page.items or []
            if item.track is not None and item.played_at is not None
        ]
        names = await self._source_names(spotify, history)
        plays = [_play(item, names) for item in history]
        return await self._listening_store.add_plays(plays)

    async def _source_names(
        self, spotify: SpotifyClient, history: list[PlayHistory]
    ) -> dict[str, str | None]:
        playlists = {uri for item in history if (uri := _playlist_uri(item))}
        names = await self._listening_store.source_names(playlists)
        for uri in playlists - names.keys():
            name = await _playlist_name(spotify, uri)
            await self._listening_store.save_source_name(uri, name)
            names[uri] = name
        return names


def _playlist_uri(item: PlayHistory) -> str | None:
    context = item.context
    if context is None or context.type != "playlist":
        return None
    return context.uri


async def _playlist_name(spotify: SpotifyClient, uri: str) -> str | None:
    playlist_id = uri.rpartition(":")[2]
    try:
        playlist = await spotify.playlists.get(playlist_id)
    except SpotifyError as error:
        # Apps in Development Mode cannot read playlists made by Spotify.
        logger.info("Spotify did not reveal the name of %s: %s", uri, error)
        return None
    return playlist.name


def _play(item: PlayHistory, playlist_names: dict[str, str | None]) -> Play:
    track = item.track
    played_at = item.played_at
    if track is None or played_at is None:
        raise ValueError("A play needs a track and a time")
    artists = tuple(artist.name for artist in track.artists or [] if artist.name)
    duration_seconds = (
        round(track.duration_ms / 1000) if track.duration_ms is not None else None
    )
    context = item.context
    source_type = context.type if context is not None else None
    source_uri = context.uri if context is not None else None
    return Play(
        played_at=played_at,
        track=track.name or track.uri or "unknown track",
        artists=artists,
        album=track.album.name if track.album is not None else None,
        track_uri=track.uri or "",
        duration_seconds=duration_seconds,
        source_type=source_type,
        source_uri=source_uri,
        source_name=_source_name(track, source_type, source_uri, playlist_names),
    )


def _source_name(
    track: Track,
    source_type: str | None,
    source_uri: str | None,
    playlist_names: dict[str, str | None],
) -> str | None:
    match source_type:
        case "playlist" if source_uri is not None:
            return playlist_names.get(source_uri)
        case "album" if track.album is not None:
            return track.album.name
        case "artist":
            return next(
                (
                    artist.name
                    for artist in track.artists or []
                    if artist.uri == source_uri
                ),
                None,
            )
        case "collection":
            return _LIKED_SONGS
        case _:
            return None

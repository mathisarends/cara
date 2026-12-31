import asyncio

from spotifyify import PlayHistory, SpotifyClient, SpotifyScope

from cara.integrations import Event, EventWriter


class ListeningHistory:
    name = "listening-history"

    def __init__(self, interval_seconds: int) -> None:
        self._interval_seconds = interval_seconds

    async def run(self, events: EventWriter) -> None:
        scopes = [SpotifyScope.USER_READ_RECENTLY_PLAYED]
        async with SpotifyClient(scopes=scopes) as spotify_client:
            while True:
                after = int(events.cursor) if events.cursor is not None else None
                plays = spotify_client.player.iter_recently_played(
                    after=after, limit=50
                )
                batch = []
                latest = after
                async for play in plays:
                    if play.played_at is None:
                        continue
                    timestamp = int(play.played_at.timestamp() * 1000)
                    latest = max(latest or 0, timestamp)
                    if event := _track_played(play):
                        batch.append(event)
                cursor = str(latest) if latest != after else None
                await events.append(batch, cursor=cursor)
                await asyncio.sleep(self._interval_seconds)


def _track_played(play: PlayHistory) -> Event | None:
    track = play.track
    if track is None or play.played_at is None:
        return None
    track_id = track.id or track.uri or track.name
    if not track_id:
        return None
    artists = ", ".join(artist.name for artist in track.artists or () if artist.name)
    return Event(
        id=f"{track_id}:{play.played_at.isoformat()}",
        type="track.played",
        occurred_at=play.played_at,
        data={
            "track_id": track.id,
            "track": track.name,
            "artist": artists,
            "album": track.album.name if track.album else None,
        },
    )

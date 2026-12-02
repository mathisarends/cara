# Playlists

## Find the user's playlist

For “my Focus playlist”, start with `spoti playlist list --limit 50 --json`. Follow a returned `next` cursor with `--cursor` if needed. Match the name and owner and keep the returned playlist URI. For a public catalog request, use `spoti catalog search "Focus" --type playlist --json`. A playlist link supplied by the user already identifies the target.

Play the selected playlist with `spoti player play PLAYLIST_URI --json`. To inspect its contents, use `spoti catalog items PLAYLIST_URI --limit 50 --json`. Spotify exposes playlist contents for owned or collaborative playlists. An access error on another playlist leaves its contents unknown.

## Add music and verify the edit

For “add this song to Road Trip”, capture the current item's URI with `spoti player status --json` before looking up the playlist. The song may change while you resolve the destination. For a named song, search by title and artist with `spoti catalog search "track:Teardrop artist:Massive Attack" --type track --json`.

Use `spoti playlist add PLAYLIST_URI TRACK_URI --json` with the two resolved values. Multiple track or episode URIs can follow the playlist URI in the requested order. If the user asks for a new playlist, `spoti playlist create "Road Trip" --json` creates a private one by default. Use the URI from that response for subsequent additions.

An append can create duplicate tracks. If the user says “only if missing”, check the playlist's pages first. After an uncertain write, inspect the contents before repeating the append.

## Remove or replace items

`spoti playlist remove PLAYLIST_URI TRACK_URI --json` removes every occurrence of that track. Use `playlist replace` when the request calls for overwriting the contents. `playlist delete` removes the playlist from the user's library.

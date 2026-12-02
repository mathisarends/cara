---
name: spotify
description: Find songs, albums, artists, playlists, or podcasts on Spotify, control Spotify playback, or use the user's library and listening history.
---

Use `run_command` with the `spogo` program. Add `--plain` for tab-separated output. Search results list the type, ID, name, and owner or artist.

```
spogo --plain search track "<query>"          # also: album, artist, playlist, show, episode
spogo --plain library playlists list          # the user's own playlists
spogo --plain user top-tracks
spogo --plain user history
spogo --plain status
spogo --plain device list                     # id, name, active
spogo play spotify:playlist:<id> --device "<device name>"
spogo pause                                   # also: next, prev
spogo volume 40
spogo shuffle on
spogo queue add spotify:track:<id>
```

Build a URI from a result as `spotify:<type>:<id>`, for example `spotify:playlist:37i9dQZF1DWZeKCadgRdKQ`.

For the user's personal references, such as "meine Fokus-Playlist", check the user's own playlists before you search the catalog. Note lasting matches in TOOLS.md or USER.md.

When Cara supplies a room directory, use the requested room's music output. For Sonos, pass the URI to the sonos skill's `sonos open`. For Spotify Connect, select the matching playback device and ask if it is unavailable. In a single-room setup without a directory, use the Sonos speaker or Spotify device named in TOOLS.md, or the active device. Say what you are starting in one short sentence.

If a command reports missing cookies, tell the user to run `spogo auth import` on the computer. Do not try to sign in yourself.

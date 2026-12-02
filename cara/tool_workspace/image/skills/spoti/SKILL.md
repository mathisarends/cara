---
name: spoti
description: Play a requested Spotify track or album, move playback to a speaker, adjust volume, or add music to the queue.
---

### Play a request on a particular speaker

For “play Teardrop by Massive Attack in the kitchen”, resolve the music and speaker independently.

1. Run `spoti catalog search "track:Teardrop artist:Massive Attack" --type track --limit 5 --json`. Match title, artist and any requested version. Take the URI from the result. A supplied Spotify URI or open.spotify.com link can go straight to the player. For an album, search with `--type album` and use its album URI to preserve track order.
2. Run `spoti device list --json`. Match the requested speaker to an available device and take its ID. If the kitchen speaker is missing, report the available choices. Omit the device argument when the user wants the active player.
3. Run `spoti player play TRACK_URI --device DEVICE_ID --json` with the resolved values. Read `spoti player status --json` to verify the playing item and destination. If authorization fails, `spoti auth status --json` checks the workspace's selected profile.

### Continue, move or queue

- “Keep playing here” can use `spoti player resume --device DEVICE_ID --json`. To move an existing session while preserving its playing or paused state, use `spoti device transfer DEVICE_ID --no-play --json`.
- For “a little quieter”, read the current volume from player status, calculate the new percentage, then use `spoti player set --volume 35 --device DEVICE_ID --json` with that value.
- “Queue this” appends a resolved track or episode with `spoti queue add TRACK_URI --json`. Inspect upcoming items with `spoti queue list --json`. When a multi-item append partially fails, the JSON error's `applied` list identifies successful additions. Replaying those entries creates duplicates.

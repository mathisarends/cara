---
name: spoti
description: Use spoti to control Spotify playback and devices, manage playlists and saved music, or look up listening history.
---

# Spotify

Use `spoti player status --json` for the current track and playback device. For "this song", capture its URI before looking up a destination. If authorization fails, inspect the selected profile with `spoti auth status --json`.

Read the guide for the requested operation with `cat` under `/opt/cara/skills/spoti/`.

- [Playback and devices](references/playback.md) for catalog search, playing an album or track, transferring playback, volume and queue changes.
- [Playlists](references/playlists.md) for finding or playing a playlist, creating one or adding tracks and episodes.
- [Library and history](references/library.md) for saved items, recent plays and top artists or tracks.

---
name: spoti-library
description: Save Spotify favourites, find saved albums or tracks, and answer questions about recent listening or top artists.
---

### Save or find a favourite

For “like this song”, read `spoti player status --json` and take the current track's URI. If there is no current item, ask which song the user means. Run `spoti library add TRACK_URI --json`, then `spoti library contains TRACK_URI --json` with that same URI. For “is this saved?”, the membership check alone answers the question.

For “which albums have I saved?”, use `spoti library list --type album --limit 20 --json`. Supported types are track, album, show and episode. Continue with the returned cursor when the requested item or range extends beyond the first page.

### Answer listening-history questions

- “What played before this?” Read the current item from player status and recent tracks from `spoti user history --limit 10 --json`. History is newest first. Match the reported play times so repeated plays of the same track remain distinct.
- “Who have I listened to most lately?” Use `spoti user top --type artist --time-range short --limit 5 --json`. Use `--type track` for songs. Short, medium and long cover approximately four weeks, six months and one year. Report the ranking with the time window.

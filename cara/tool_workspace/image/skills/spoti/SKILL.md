---
name: spoti
description: Use spoti to search Spotify, control Connect devices and playback, edit playlists and saved music, and inspect listening history.
---

# spoti · Spotify

Run `spoti <namespace> <command> --json`. Media arguments take Spotify URIs or open.spotify.com links. Resolve song titles with `catalog search` and speaker names with `device list`. Use `spoti playlist add --help` for one command's accepted arguments or `spoti --help --json` for the full command contract.

| Namespace | Commands and scope | Example |
| --- | --- | --- |
| `auth` | `setup`, `login`, `status`, `logout` for the Spotify account | `spoti auth status --json` |
| `catalog` | `search` by text, `get` a resource, `items` for its contents | `spoti catalog search "track:Teardrop artist:Massive Attack" --type track --json` |
| `device` | `list` online Connect devices, `transfer` the current session | `spoti device transfer DEVICE_ID --no-play --json` |
| `player` | `status`, `play`, `resume`, `pause`, `next`, `prev`, `seek`, `set` volume, shuffle or repeat | `spoti player play TRACK_URI --device DEVICE_ID --json` |
| `queue` | `list` upcoming items, `add` tracks or episodes | `spoti queue add TRACK_URI --json` |
| `playlist` | `list`, `create`, `update`, `delete` playlists, or `add`, `remove`, `replace` their contents | `spoti playlist add PLAYLIST_URI --current --json` |
| `library` | `list`, `contains`, `add`, `remove` saved items | `spoti library add --current --json` |
| `user` | `history` for recent plays, `top` for ranked artists or tracks | `spoti user top --type artist --time-range short --json` |

For “play this in the kitchen”, pass the resolved item URI and device ID to `player play`. For “move what's playing to the kitchen”, `device transfer DEVICE_ID --no-play` preserves the playing or paused state. When “this song” refers to the current track and a playlist still needs resolving, capture the URI with `spoti player status --json` before the track changes.

Read the relevant workflow with `cat` under `/opt/cara/skills/spoti/`.

- [Playback](references/playback.md) for matching versions, choosing a destination and recovering from a partial queue append.
- [Playlists](references/playlists.md) for owned and public playlists, pagination and avoiding duplicate additions.
- [Library and history](references/library.md) for membership checks, repeated plays and ranking windows.

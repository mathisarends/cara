---
name: sonoscli
description: Use the sonos CLI to control local Sonos speakers, groups, inputs and volume, recall scenes, or play music from favorites, queues and linked services.
---

# sonoscli · Sonos speakers

The executable is `sonos`. Run `sonos discover --format json` to find rooms, then `sonos status --name "Kitchen" --format json` for one speaker. Substitute the requested room in the examples. If multicast discovery fails and the speaker IP is known, use `--ip` with that address.

## Namespaces

| Namespace | Commands and scope | Example |
| --- | --- | --- |
| `volume` | `get`, `set` one speaker's level | `sonos volume set 15 --name "Kitchen"` |
| `group` | `status`, `join`, `unjoin`, `dissolve`, `party`, `solo`, group-wide `volume` and `mute` | `sonos group join --name "Kitchen" --to "Office"` |
| `scene` | `save`, `list`, `apply`, `delete` presets for grouping and volume | `sonos scene save "Dinner"` |
| `queue` | `list`, `play`, `remove`, `clear` entries on the target player | `sonos queue play 3 --name "Kitchen"` |
| `favorites` | `list`, `open` a Sonos favorite | `sonos favorites open "Morning Radio" --name "Kitchen"` |
| `smapi` | `services`, `categories`, `browse`, `search` through Sonos music services | `sonos smapi search "Miles Davis" --service "Spotify" --category albums --name "Kitchen"` |
| `search` | `spotify` searches the Spotify Web API using Spotify client credentials | `sonos search spotify "Miles Davis" --type album` |
| `auth` | `smapi begin` and `smapi complete` link a music service | `sonos auth smapi begin --help` |
| `config` | `path`, `get`, `set`, `unset` local CLI defaults | `sonos config get` |

## Direct commands

- **Transport** — `sonos play --name "Kitchen"` resumes playback. `pause`, `stop`, `next` and `prev` use the same target. `sonos mute on --name "Kitchen"` mutes that speaker.
- **Spotify items** — `sonos open TRACK_URI --name "Kitchen"` starts playback. Use `enqueue` to append the item for later.
- **Streams and inputs** — `play-uri` sends a URI to the speaker. `play-url` serves a URL through a local proxy that must stay reachable during playback. `sonos linein --from "Office" --name "Kitchen"` routes a physical input. `tv` selects TV audio on a compatible target.
- **Live events** — `sonos watch --name "Kitchen"` streams changes. Add `--duration 10s` for a bounded observation.

Use `sonos <command> --help` for flags or `sonos <namespace> <command> --help` for a nested command. Read the relevant workflow with `cat` under `/opt/cara/skills/sonoscli/`.

- [Groups](references/groups.md) for selecting the coordinator and changing group membership.
- [Music sources](references/music.md) for playing a favorite, choosing a queue position or opening a service search result.

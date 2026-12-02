---
name: sonoscli
description: Use sonos to control local Sonos speakers, room groups, favorites, playback queues and music services linked to Sonos.
---

# Sonos speakers

Use `sonos discover --format json` to resolve the requested room. Target its speaker by name, for example `sonos status --name "Kitchen" --format json`. If multicast discovery fails and the speaker IP is known, use `--ip` with that address.

Use `sonos pause --name "Kitchen"` to pause playback or `sonos play --name "Kitchen"` to resume. Set an absolute volume with `sonos volume set 15 --name "Kitchen"`, substituting the requested level and room.

Read the matching guide with `cat` under `/opt/cara/skills/sonoscli/`.

- [Groups](references/groups.md) for synchronizing rooms, identifying the coordinator or separating speakers.
- [Music sources](references/music.md) for Sonos favorites, queue positions and searches through a linked service.

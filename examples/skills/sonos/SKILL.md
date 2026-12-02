---
name: sonos
description: Play, pause, skip, or change the volume on Sonos speakers, group rooms, play Sonos favorites, or show what a speaker is playing.
---

Control Sonos with `run_command` and the `sonos` program. Name the speaker with `--name "<room speaker>"` on every command. Add `--format tsv` when you need to read the output.

```
sonos discover --format tsv                 # speaker name, IP, ID
sonos status --name "Kitchen"               # track, state, volume
sonos play --name "Kitchen"                 # also: pause, stop, next, prev
sonos volume get --name "Kitchen"
sonos volume set --name "Kitchen" 25        # 0-100
sonos mute --name "Kitchen" on
sonos open --name "Kitchen" spotify:playlist:<id>
sonos enqueue --name "Kitchen" spotify:track:<id>
sonos favorites list --name "Kitchen" --format tsv
sonos favorites open --name "Kitchen" "<exact title>"   # or --index 2
sonos group status --format tsv
sonos group join --name "Bath" --to "Kitchen"
sonos group solo --name "Bath"
```

When Cara supplies a room directory, use the target room's music output. Match its IP to the speaker returned by `discover` and use the exact Sonos name. Ask when the room has no suitable music output. In a single-room setup without a directory, check TOOLS.md for the default speaker. If no speaker is known, run `discover`. Use the only speaker if there is one, otherwise ask. Save learned mappings in TOOLS.md.

To play Spotify music on Sonos, find the item's Spotify URI with the spotify skill, then start it with `sonos open`. Use `enqueue` to add something without interrupting the current track.

Volume changes are absolute. For "lauter" or "leiser", read the volume first and change it by about 10. Never set it above 60 without an explicit number from the user. Run `sonos <command> --help` when you need an option that is not listed here.

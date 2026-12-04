---
name: sonos
description: Play, pause, skip, or change the volume on Sonos speakers, group rooms, play Sonos favorites, or show what a speaker is playing.
---

Control Sonos with `run_command` and the `sonos` program. Address the speaker with `--ip <ip>` on every command. `--name "<speaker>"` works too, but first searches the network, which takes seconds. Add `--format tsv` when you need to read the output.

```
sonos discover --format tsv                 # speaker name, IP, ID
sonos status --ip <ip>                      # track, state, volume
sonos play --ip <ip>                        # also: pause, stop, next, prev
sonos volume get --ip <ip>
sonos volume set --ip <ip> 25               # 0-100
sonos mute --ip <ip> on
sonos open --ip <ip> spotify:playlist:<id>
sonos enqueue --ip <ip> spotify:track:<id>
sonos favorites list --ip <ip> --format tsv
sonos favorites open --ip <ip> "<exact title>"   # or --index 2
sonos group status --format tsv
sonos group join --ip <ip> --to <coordinator ip>
sonos group solo --ip <ip>
```

When Cara supplies a room directory, use the IP of the target room's music output. Ask when the room has no suitable music output. In a single-room setup without a directory, take the default speaker's IP from TOOLS.md. If no speaker is known, or a command cannot reach its IP, run `discover`. Use the only speaker if there is one, otherwise ask. Save the speaker's name and IP in TOOLS.md.

To play Spotify music on Sonos, find the item's Spotify URI with the spotify skill, then start it with `sonos open`. Use `enqueue` to add something without interrupting the current track.

Volume changes are absolute. For "lauter" or "leiser", read the volume first and change it by about 10. Never set it above 60 without an explicit number from the user. Run `sonos <command> --help` when you need an option that is not listed here.

---
name: hue-lights
description: Switch, dim, color, or set scenes on Philips Hue lights, rooms, and zones, or check their state.
---

Control Hue with `run_command` and the `huego` program. Add `--json` when you need IDs or the full state.

```
huego light list                                 # also: room list, zone list, scene list
huego light update <target> --on --brightness 60 --transition 1
huego light update <target> --off
huego light update <target> --toggle
huego light update <target> --brightness 30      # 0 turns the target off
huego light update <target> --brightness-delta -15
huego light update <target> --color "#ffc080" --brightness 40
huego light update <target> --temperature 2700
huego home update --off                          # every light at once
huego scene activate "<room>/<scene>" --transition 2
```

`light`, `room`, and `zone` take the same commands. Use `room` or `zone` to act on all of its lamps, and `home` without a target for the whole home. A target is a full name or an ID from the list commands. Combine settings in one `update`. Brightness, color, and temperature also turn the lights on. Scene names repeat across rooms, so name the room or zone before the slash.

When Cara supplies a room directory, resolve "here" to the current voice input's room and use its configured `hue_room` for room-wide commands. Ask if the target room has no Hue mapping. Use TOOLS.md for individual lamp aliases and for single-room installations without a directory. If a name does not match, list the resources and ask when two fit. When you learn a lasting alias, such as "Leselampe" meaning the lamp "Hue go 1", add it to TOOLS.md.

Dim with a negative `--brightness-delta`, and keep the current color unless the user asks for another one. Tell the user when a command fails. Do not repeat it unchanged. Exit code 3 means that no resource or several match the name, 4 that the user has to run `huego setup` once, and 5 that the bridge does not answer.

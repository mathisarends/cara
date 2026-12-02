---
name: hue-lights
description: Switch, dim, color, or set scenes on Philips Hue lights, rooms, and zones, or check their state.
---

Control Hue with `run_command` and the `hueify` program. Add `--plain` to get tab-separated rows of ID, name, and state.

```
hueify --plain light list            # also: room list, zone list, scene list
hueify light on <target> --brightness 60 --transition 1
hueify light off <target>
hueify light toggle <target>
hueify light brightness <target> 30  # 0 turns the target off
hueify light color <target> "#ffc080" --brightness 40
hueify light temperature <target> 2700
hueify scene activate <scene> --transition 2
```

`light`, `room`, and `zone` take the same commands. Use `room` or `zone` to act on all of its lamps. A target is an exact name or an ID from the list commands. Scene names repeat across rooms, so activate a scene by the ID from `scene list`.

Check TOOLS.md for the names this home uses, such as which room counts as "here" or what the user calls a lamp. If a name does not match, list the resources and pick the closest one. Ask when two resources fit. When you learn a lasting mapping, such as "Leselampe" meaning the lamp "Hue go 1", add it to TOOLS.md.

Lower brightness gradually with `brightness`, and keep the current color unless the user asks for another one. Tell the user when a command fails. Do not repeat it unchanged.

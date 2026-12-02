---
name: huego-scenes
description: Find and activate a saved Hue scene, save a room's current lighting as a scene, or start and stop a scheduled smart scene.
---

### Activate a saved look

For “turn on Reading in the office”, use `huego scene list --group Office --json` with the actual room or zone name. Pick the matching scene UUID. A qualified name such as `Office/Reading` also distinguishes scenes that share a name.

Use `huego scene activate "Office/Reading" --json`. If asked for a ten-second fade to 40%, add `--transition 10 --brightness 40` to that activation. This leaves the saved preset available for future use. Read the resulting lights with `huego room get Office --json` once the fade completes.

### Remember the current lights

For “save the office like this as Movie Night”, list the room's scenes first. If the name is new, use `huego scene create "Movie Night" --room Office --capture --json`. For an explicit request to overwrite the existing look, use `huego scene update "Office/Movie Night" --capture --json`. Read the saved per-light actions with `huego scene get "Office/Movie Night" --json`. Capturing a room requires no activation.

### Follow a time-of-day scene

Use `huego smart-scene list --group Office --json` to find scheduled scenes. To start following the selected schedule, use `huego smart-scene update SCENE_ID --active true --json`. To stop, pass `--active false`. Read its active state with `huego smart-scene get SCENE_ID --json`.

---
name: huego
description: Use huego for live Philips Hue lighting, saved and scheduled scenes, sensor readings and device health.
---

# Philips Hue

## Resolve the target

Use `huego room list --json` for rooms, `huego zone list --json` for zones, and `huego light list --json` for individual lamps and their rooms. Use the resolved UUID when names repeat. For “here”, use the room identified by Cara's conversation context. If the room is unknown and several rooms fit, ask which one.

## Set the requested state

- “Warm light in the kitchen at 30%, slowly” maps to `huego room update ROOM_ID --on --brightness 30 --temperature 2700 --transition 3 --json`. Substitute the resolved ID. The bridge applies the settings in one grouped write. Temperature is in kelvin and transition time is in seconds.
- “Dim the desk lamp by ten points” uses `huego light update LIGHT_ID --brightness-delta -10 --json`. “Dim it to 10%” uses `--brightness 10`. If a relative update times out, inspect the lamp before retrying so it doesn't dim twice.
- For a colour request, `huego light get LIGHT_ID --json` shows the lamp's capabilities. Use `huego light update LIGHT_ID --on --color blue --json` on a colour-capable lamp. For “turn off the kitchen”, use `huego room update ROOM_ID --off --json`.

Read the addressed resource back with `huego room get ROOM_ID --json`, `huego zone get ZONE_ID --json` or `huego light get LIGHT_ID --json`. Allow a requested fade to finish before checking final brightness. If the bridge is unreachable, use `huego bridge get --json` to distinguish a connection problem from an unknown light.

## Scenes and sensors

Read the matching guide with `cat` under `/opt/cara/skills/huego/`.

- [Scenes](references/scenes.md) for recalling a preset, capturing current lighting or changing a smart scene's schedule state.
- [Sensors](references/sensors.md) for measurements, battery levels and connectivity.

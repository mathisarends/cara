---
name: huego
description: Use huego to control Philips Hue lights, rooms, zones and scenes, inspect sensors and bridge events, or manage existing Hue automations.
---

# huego · Philips Hue

Run `huego <namespace> <command> --json` against the paired bridge. Use `huego <namespace> --help` for its commands and append `--help` to a command for arguments and flags. `setup`, `events` and `api` are direct commands.

| Namespace | Commands and scope | Example |
| --- | --- | --- |
| `light` | `list`, `get`, `identify`, `update` one lamp | `huego light get "Desk" --json` |
| `room` | `list`, `get`, `identify`, `update` a room and its lights together | `huego room update "Kitchen" --on --brightness 30 --json` |
| `zone` | Same commands for a configured zone, which can span rooms | `huego zone list --json` |
| `home` | `get`, `identify`, `update` across the whole bridge | `huego home get --json` |
| `scene` | `list`, `get`, `activate`, `create`, `update`, `delete` saved looks | `huego scene activate "Office/Reading" --json` |
| `smart-scene` | `list`, `get`, `update` a scene that follows a schedule | `huego smart-scene list --group Office --json` |
| `automation` | `list`, `get`, `update` an existing routine or timer | `huego automation update AUTOMATION_ID --enabled false --json` |
| `sensor` | `list`, `get`, `update` individual sensor services | `huego sensor list --type temperature --json` |
| `device` | `list`, `get` hardware and battery details, `update` its switchable sensors together | `huego device get DEVICE_ID --json` |
| `bridge` | `get` the connected bridge's identity and firmware | `huego bridge get --json` |

For pairing, `huego setup --ip BRIDGE_IP` registers the CLI with the bridge. For live changes, `huego events --type light,grouped_light --json` streams until interrupted. For raw CLIP v2 resources, `huego api get device --json` reads the device collection.

Resolve names with the matching `list` command and use the returned ID when names repeat. For “here”, use the room identified in the conversation. Ask for the room if several fit. A brightness value is absolute, while `--brightness-delta` is relative. Check the light's state before retrying a relative change after a timeout.

Read the relevant workflow with `cat` under `/opt/cara/skills/huego/`.

- [Lighting](references/lighting.md) for color capabilities, color temperature, fades and checking final state.
- [Scenes](references/scenes.md) for capturing a room, recalling a saved look and starting a schedule.
- [Sensors](references/sensors.md) for matching a reading to a device and diagnosing stale readings.

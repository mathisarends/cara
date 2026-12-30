---
name: hue-activity
description: Configure which Philips Hue lights or rooms react to Cara's wake word, listening, thinking, speaking, timeout warning, or conversation end.
---

Read `hue.yaml` with `read_file`. If it is missing, create it with `write_file`. For an existing file, use `edit` to change the requested rule and preserve other entries.

```yaml
listening:
  - {kind: room, target: Office, action: ambient}
thinking:
  - {kind: room, target: Office, action: ambient}
speaking:
  - {kind: room, target: Office, action: ambient}
```

Each event (`wake_word`, `listening`, `timeout_warning`, `thinking`, `speaking`, `idle`) takes a list. For `target`, `scene`, and each entry in `lights`, prefer a pair such as `{label: Desk, id: "<Hue resource UUID>"}` when you know the bridge ID. Keep the ID when a label changes. Cara addresses the ID even after a rename. A bare UUID or the full Hue name also works. If only a name is known, use it. If the target is unclear, ask which resource to use.

Use `timeout_warning` for a static action two seconds before the listening window closes. For a dedicated indicator, dim it with `fade_on` and a lower brightness. Cara reapplies `listening` if speech starts during the warning. Use `idle` to fade the indicator off when the conversation ends. Only `listening`, `thinking` and `speaking` accept `ambient`.

Use `ambient` to keep each lamp's current color and leave off lamps off. Listening waits for detected speech, brightens and holds steady. Thinking breathes gently. Speaking follows the syllables of Cara's reply. The lift scales down with dim lights and never exceeds eleven brightness points. Above 96% brightness the light dips slightly instead. To switch from a speaking scene to this behavior, keep its target and light selection, replace the action with `ambient` and remove the `scene` field. Leave `idle` empty unless the user specifically asks for another action.

Cara keeps light settings current through the Hue event stream. For the fastest response, use the same targets across phases and a Hue Entertainment area containing exactly those lamps. Cara streams at 50 Hz when the area is available, all selected lights are on, their colors can be represented, and Cara has the matching `HUE_CLIENT_KEY` from `huego setup`. Otherwise Cara uses slower, brightness-only fades on lit lamps. On Sonos, timing starts when the speaker fetches the clip.

Use `action: scene` with the exact scene name or ID in the target room. Any room action accepts a `lights` list of room member names or IDs. Omit it for the whole room. An empty list skips the action. With selected lights, Cara applies each lamp's saved scene settings individually. Use `fade_on` for a single color.

`pulse` briefly blinks. `fade_on` accepts optional brightness (1–100), quoted hex color (`"#RRGGBB"`) and seconds. `fade_off` accepts optional seconds. Both fades leave the new state in place. Omit an event or give it `[]` to skip it. Use `{}` to disable all rules. Cara reads the file again at the next event.

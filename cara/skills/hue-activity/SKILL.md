---
name: hue-activity
description: Configure which Philips Hue lights or rooms react to Cara's wake word, listening, thinking, speaking, or conversation end.
---

Read `hue.yaml` with `read_file`. If it is missing, create it with `write_file`. For an existing file, use `edit` to change the requested rule and preserve other entries.

```yaml
wake_word:
  - {kind: light, target: Desk, action: pulse}
speaking:
  - {kind: room, target: Office, action: fade_on, color: "#ffc080", brightness: 35, seconds: 0.5}
```

Each event (`wake_word`, `listening`, `thinking`, `speaking`, `idle`) takes a list. Use the exact Hue light or room name, or its resource ID. If the target is unclear, ask which Hue name to use.

`pulse` briefly blinks. `fade_on` accepts optional brightness (1–100), quoted hex color (`"#RRGGBB"`) and seconds. `fade_off` accepts optional seconds. Both fades leave the new state in place. Omit an event or give it `[]` to skip it. Use `{}` to disable all rules. Cara reads the file again at the next event.

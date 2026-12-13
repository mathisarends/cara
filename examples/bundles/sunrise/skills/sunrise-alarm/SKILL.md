---
name: sunrise-alarm
description: Wake the user with a sunrise on Philips Hue lights; schedule, list, skip, change, or stop daylight alarms.
---

A sunrise dims a Hue scene to 1% and lets the bridge fade it to full scene brightness over the profile's duration. Start it with `run_command` and the `huerise` program. Always pass the profiles file of this bundle; relative paths start in your workspace.

```
huerise start --config bundles/sunrise/profiles.yml --json            # default profile
huerise start weekend --config bundles/sunrise/profiles.yml --json    # another profile
huerise start --duration 20m --config bundles/sunrise/profiles.yml --json
huerise profiles --config bundles/sunrise/profiles.yml --json
huego scene list                                                      # scene names for profiles
```

`huerise` returns immediately and the bridge runs the fade, so nothing has to keep running. `start` prints `{"profile", "scene", "duration_seconds", "ends_at"}`.

## Profiles

`bundles/sunrise/profiles.yml` holds the sunrises. Read it with `read_file`, change it with `edit`, and create it with `write_file` if it is missing:

```yaml
profiles:
  default:
    scene: Bedroom/Energize
    duration: 30m
  weekend:
    scene: Bedroom/Relax
    duration: 45m
```

`scene` is a name from `huego scene list`, best as `<room>/<scene>` because scene names repeat across rooms, or a scene ID. The scene's stored state is the end of the sunrise, so a bright, cool scene wakes more than a warm, dim one. `duration` is at most `100m`, such as `90s`, `30m` or `1h`. Profile names use letters, digits, `-` and `_`. With more than one profile, one must be named `default`. Before you write the first profile, ask which room the user sleeps in unless TOOLS.md says so, list the scenes, and propose a bright scene in that room with 30 minutes.

## Scheduling an alarm

The wake time is when the light reaches full brightness, so the sunrise starts one duration earlier: for 6:30 with 30 minutes, schedule 6:00. Tell the user both times. If the wake time is closer than the duration, start now with `--duration` set to the time that is left.

Schedule every alarm with `schedule_routine`, never with `remind`: a reminder speaks when it starts and would wake the user before the light. Keep the instruction short, because this skill describes the run:

- Recurring: cron `0 6 * * 1-5`, instruction `Sunrise alarm, profile default, wake time 06:30.`
- Once: pin the date in the cron, for 2026-12-03 `0 6 3 12 *`, and add `once` to the instruction: `Sunrise alarm, profile default, wake time 06:30, once.`

Use one routine per profile and schedule, with the profile's own duration. Check `list_automations` first and replace an existing sunrise routine for the same days instead of adding a second one. Cara must be running at the start time; a routine that starts more than five minutes late is skipped. Do not add a spoken greeting unless the user asks for one; then add a reminder at the wake time.

## Running a scheduled sunrise

When an `[Automation]` routine asks for a sunrise alarm:

1. Read `bundles/sunrise/skip.txt` if it exists. If it lists today's date, remove that line with `edit` and stop without starting the sunrise.
2. Run `huerise start <profile> --config bundles/sunrise/profiles.yml --json`.
3. For a `once` routine, find it with `list_automations` and cancel it with `cancel_automation`.
4. On success, give an empty final answer. Anything you write is spoken aloud and would wake the user too early. On failure, answer with one short sentence that the alarm light failed and why, so a sound still wakes the user.

## Changing, skipping, and stopping

- "Not tomorrow" or "I'm off on Friday": add the date as `YYYY-MM-DD` on its own line to `bundles/sunrise/skip.txt`. Do not cancel a recurring routine for one day.
- A new wake time or other weekdays: cancel the routine and schedule a new one.
- Longer, shorter, brighter, or warmer: change the profile. The next run uses it.
- "Stop" or "turn the light off" during a sunrise: any command to the lights ends the fade. Turn the room off with `huego room update <room> --off`, or set a calmer brightness with `huego room update <room> --brightness 20` if the user only wants less light.
- "Which alarms do I have?": answer from `list_automations` with wake times, not start times, and mention dates from `skip.txt`.

## Failures

`huerise` exits with 2 for a bad argument or profiles file, 3 for an unknown profile or scene, 4 when the profiles file or `huego` is missing or `huego` is not paired with the bridge, and 5 when the bridge is unreachable. With `--json`, errors print `{"error", "code"}`. Fix exit 2 and 3 in the profiles file, using `huego scene list` for 3. For exit 4 without a profiles file, create it. For exit 4 otherwise, tell the user to install the programs and pair once: `go install github.com/mathisarends/huego@v0.3.0`, `go install github.com/mathisarends/huerise@latest`, then `huego setup` and press the bridge's link button. Do not repeat a failed command unchanged.

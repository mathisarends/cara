---
name: fitbit-health
description: Read the user's sleep, steps, heart rate, workouts and body measurements from their Fitbit or Pixel Watch and summarize them.
---

`fitbitctl` reads the user's data from the Google Health API. It only reads; it cannot log anything. Run it with `run_command` and always pass `--json --compact`, which also guarantees that it never prompts or opens a browser. A command must finish within 30 seconds and print less than 1 MiB, so ask for short ranges and prefer rollups over raw lists.

```
fitbitctl --json --compact data daily-rollup steps --start 2026-12-02 --end 2026-12-03
fitbitctl --json --compact data reconcile sleep --start 2026-12-02T00:00:00+01:00 --end 2026-12-03T00:00:00+01:00
fitbitctl --json --compact data list daily-resting-heart-rate --start 2026-11-25 --end 2026-12-03
fitbitctl --json --compact data rollup heart-rate --start 2026-12-02T14:00:00+01:00 --end 2026-12-02T15:00:00+01:00 --window 15m
fitbitctl --json --compact data list exercise --start 2026-11-25 --end 2026-12-03
fitbitctl --json --compact data describe TYPE
fitbitctl --json --compact device list
```

## Ranges and time zones

`--start` is inclusive and `--end` is exclusive, so a single day runs from that day to the next. Use the user's local date and time from your context:

- Daily types (`daily-…`) and `daily-rollup` take plain dates and use the user's calendar days.
- Everything else compares exact moments, and a plain date there means UTC midnight. Pass RFC3339 timestamps with the local offset instead, such as `2026-12-02T00:00:00+01:00`.
- `sleep` filters by when the sleep ended, so "last night" is the range from today's local midnight to tomorrow's.

## Which data type

| Question | Command |
| --- | --- |
| Steps, distance, calories, active minutes on a day or week | `data daily-rollup` with `steps`, `distance`, `total-calories`, `active-minutes` or `active-zone-minutes` |
| Steps or heart rate within a day | `data rollup` with `--window 1h` or `15m` |
| Sleep duration and stages | `data reconcile sleep` |
| Resting pulse, HRV, SpO2, breathing rate, VO2 max | `data list` with `daily-resting-heart-rate`, `daily-heart-rate-variability`, `daily-oxygen-saturation`, `daily-respiratory-rate` or `daily-vo2-max` |
| Workouts | `data list exercise`, then `data get exercise ID` with the last segment of its `name` |
| Weight and body fat | `data list weight` or `body-fat` |
| Battery and last sync of the watch | `device list` |

For any other type run `data types --json --compact --fields=id,operations` and `data describe TYPE`. Not every type supports every operation, and some types, such as ECG, may be empty even when granted. `heart-rate` and the calorie rollups accept at most 14 days per request and other rollups 90 days; split longer ranges into several commands. Avoid raw `data list heart-rate` beyond an hour, because it returns one point per measurement.

## Answering

The watch syncs through the phone app first, so the newest data can be minutes or hours old. If the range is empty, say that nothing has synced yet rather than that nothing happened, and use `device list` to tell when the watch last synced.

Answer in one or two spoken sentences with rounded numbers and everyday units: hours and minutes of sleep, thousands of steps, beats per minute. Compare with the previous days only when it helps, for example "about 2,000 more steps than your weekly average". Describe the numbers, but do not diagnose. If a value looks medically worrying, say so plainly and suggest seeing a doctor. Health data is private: do not store it in memory files unless the user asks you to.

## Failures

With `--json`, errors print `{"error": {"code", "message", "hint", "status"}}` on stderr. Exit codes:

- `2` invalid arguments or missing configuration. Fix the arguments using the `hint`. For `missing_config`, tell the user to set `FITBITCTL_CLIENT_ID` and `FITBITCTL_CLIENT_SECRET` in Cara's environment and restart Cara.
- `3` the account is not authorized or the token was rejected (`auth_required`, `refresh_failed`). Tell the user to run `fitbitctl auth login --open` once in a terminal on Cara's computer. Do not start the login yourself, and never run `auth logout` or pass `--show-secrets`.
- `4` the data type or ID was not found. Check it with `data types`.
- `1` a network or Google API failure. `fitbitctl` has already retried, so tell the user that their health data is not reachable right now.

If `fitbitctl` itself is missing, tell the user to install it with `go install github.com/mathisarends/fitbitctl/cmd/fitbitctl@v0.1.0`. Do not repeat a failed command unchanged.

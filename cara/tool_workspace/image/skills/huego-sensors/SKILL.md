---
name: huego-sensors
description: Read Philips Hue motion, temperature, daylight or contact sensors and diagnose a device's battery or bridge connectivity.
---

For “how warm is it by the hallway sensor?”, start with `huego sensor list --type temperature --json`. Match the sensor to the named device using `huego device get SENSOR_ID --json`, which accepts the sensor's service ID. If several sensors fit, use their device names to disambiguate. Read the selected measurement with `huego sensor get SENSOR_ID --json` and report it in °C.

Choose `--type light_level` for lux, `motion` for detected motion, and `contact` for open or closed. Report motion as the latest observation from that sensor. If a reading is missing, report it as unavailable.

For “why did my sensor stop responding?”, run `huego device list --json`, then `huego device get DEVICE_ID --json` for the affected device. Report the available battery and connectivity information alongside the last reading. If the device is unreachable, describe the measurement as the last reported value.

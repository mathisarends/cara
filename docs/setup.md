# Setup

The [README](../README.md) gets Cara running. This page covers the rest. Every setting lives in `~/.cara/cara.yml`; [the example](../examples/cara.yml) documents each one.

## Installing integrations

Each integration is an extra, so a home without Hue lights or a camera does not install their libraries:

| Extra        | For                                                  |
| ------------ | ---------------------------------------------------- |
| `camera`     | live video and recordings through a camera           |
| `hue`        | Hue lights and lights that follow Cara's voice       |
| `presence`   | room activity from Zigbee2MQTT                       |
| `sonos`      | Sonos speakers as audio outputs                      |
| `tracing`    | traces in Phoenix and the turn log                   |
| `voice-id`   | [speaker recognition in guest mode](voice-id.md)     |
| `all`        | everything above                                     |

```sh
uv sync --extra hue --extra sonos   # or: uv sync --all-extras
```

Camera and Hue turn on when their extra is installed. A Sonos output, presence sensors or tracing without their extra stop Cara at startup with the command that installs it.

Background tasks need the [Codex CLI](https://developers.openai.com/codex/cli), logged in with `codex login`.

## Codex subscription and API fallback

Run `codex login` and set `OPENAI_API_KEY`. To authorize one paid retry when the subscription runs out, map a listed Codex model to an API model:

```yaml
llms:
  default: codex-gpt-6-luna
  quota_fallbacks:
    codex-gpt-6-luna: gpt-6-luna
```

Cara logs each retry and tries Codex first on the next request. Temporary rate limits, login errors and interrupted streams never trigger a switch. GPT-Live and `codex app-server` are independent.

## Voice and wake word

Cara ignores sections of `cara.yml` that only older versions used, such as `deepgram`, `turn_taking` and `acknowledgements`. She names them in the log at startup, and you can delete them.

### GPT-Live

GPT-Live listens, speaks and decides whose turn it is. It passes work on to the model selected under `llms`. Set `OPENAI_API_KEY`; everything else has a default:

```yaml
openai_live:
  model: gpt-live-1.2
  voice: juni
  video: false
  speech_eagerness: medium
  acknowledgement_delay_ms: 800
  speech_start_timeout_seconds: 8
```

Audio defaults to WebSocket. Unless you enable [guest mode](voice-id.md), follow-ups share one call until nobody has spoken for `speech_start_timeout_seconds`.

Choose a [voice](https://developers.openai.com/api/docs/guides/live-conversations#voice-options) for its sound. Try `vesper` for British English or `juni` and `flitz` for German. For a [custom voice](https://developers.openai.com/api/docs/guides/custom-voices), set `voice: {id: voice_123}` using the ID from your OpenAI project. Set `voice_effect: metallic` at the top level for a slight metallic resonance.

Set the top-level `language` to `en` or `de`, or omit it to follow the speaker. Describe the personality, pace and tone in [SOUL.md](workspace.md#personality). The wake word only starts a conversation.

For GPT-Live 1.2 video, set `video: true` and use WebRTC. Install `camera` where each webcam is attached. This only makes video available. Every camera stays off until you ask Cara to look, for example with “Look, what am I holding?”. She stops when you move on or say so, and at the latest when the call ends. Earlier frames can remain in context.

Give each room its `cameras`, as in [the example](../examples/cara.yml), so that she looks through the one where you are speaking. You can also ask which cameras are available or switch to another, such as `pi.overhead`. Listing opens nothing.

`speech_eagerness` allows longer pauses (`low`) or quicker replies (`high`). `acknowledgement_delay_ms` controls when Live requests an [automatic acknowledgement](https://developers.openai.com/api/docs/guides/live-delegation#suppress-automatic-acknowledgments-while-tools-run) during backend work. It cannot guarantee silence.

An announcement for a room opens a short call of its own, in which GPT-Live reads the text out as written and hangs up.

Try one billable conversation with headphones, without home tools or saved conversations. The test uses its own settings. Pass `--soul` to share a persona with both models. It reads no other workspace files.

```sh
uv run --env-file .env python scripts/live_voice.py --microphone --soul ~/.cara/SOUL.md --voice vesper --language en
```

Compare voices with the same requests. Pause halfway through a question, interrupt an answer and ask for a correction. For an existing call use `--attach SESSION_ID` alone. Its voice and prompt were set when it started.

### Wake word

Set `wake_word.wake_word` to `hey_jarvis` (default), `hey_mycroft`, `alexa`, `hey_marvin`, `hey_cara`, `hey_argus`, `ok_jarvis`, `hey_friday`, `alfred` or `mr_anderson`. Changes apply immediately. You can also ask Cara to switch. For `hey_cara`, set `wake_word.sensitivity` to about 0.8 to reduce false activations in [German speech](../cara/voice/wake_word/resources/README.md).

For [“Hey Argus”](../cara/voice/wake_word/resources/README.md#hey-argus), try the following settings. To give the voice the same name and a dry sense of humour, use the [ARGUS example](../examples/SOUL.md) as your `~/.cara/SOUL.md`.

```yaml
wake_word:
  wake_word: hey_argus
  sensitivity: 0.9
```

Cara plays the two soft notes of Kiesel Fein when she hears the wake word. You can start speaking immediately.

After a wake word or a reply, Cara waits eight seconds by default for you to start speaking. A quieter, rising tone means you have two seconds left to start. Speaking cancels the timeout. If you stay silent, Cara goes back to waiting for the wake word without another sound. Listening windows of two seconds or less skip the warning.

Set `audio.timeout_sound` in `~/.cara/cara.yml` to `kiesel_fein` (default), `velvet`, `wood`, `glass`, or `null` to mute only the warning. To replace either sound, save a short 16-bit PCM WAV in `~/.cara/sounds/` and restart Cara. Use `wake.wav` for the wake tone and the selected filename (by default `kiesel_fein.wav`) for the warning.

Each wake-up opens a fresh session with **recent dialogue**. GPT-Live and the backend share up to five recent exchanges across rooms. Each exchange expires after five minutes. Set `conversation.context_timeout_minutes` and `conversation.max_recent_exchanges` to adjust these limits. Ask Cara to start over to clear this context. You can still ask about older conversations.

### Conversation recordings

Recording is off by default. With everyone's consent, set `record_conversations: true` under `audio` in `~/.cara/cara.yml` and restart Cara. Each conversation started by a wake word gets one timestamped MP3 in `~/.cara/recordings/`. Files stay there until you delete them.

To include the wake word, Cara saves up to 1.2 seconds from the selected microphone's buffer before detection. She combines echo-cancelled input while listening with her replies through the last follow-up. Announcements do not start recordings.

## Changing a request and background tasks

You can change a request while Cara is working. For example, ask her to look for trains to Hamburg, then add “Direct connections only.” While the search continues, Cara can briefly confirm what she understood in her own words. If the result is ready first, she answers directly with the updated constraint.

Work that takes longer does not block the conversation. Ask “Research thoroughly which heat pump suits our house, and tell me what the weather will be like” and Cara answers the weather at once while the research runs in the background. When it is done, she tells you the result in the room where you asked, as soon as nobody is speaking. Ask her what she is working on, how far a task is, or to stop it.

A running task can be changed: “Only models under 10,000 euros” reaches the research while it works. When the result depends on something only you can decide, the task asks you through Cara and waits up to `automations.task_question_wait_minutes` for your answer; without one it goes on with an assumption it names in its result.

After a task has reported, a follow-up such as “Take a closer look at the second option” continues it with everything it found, for `automations.task_follow_up_hours` after its last work.

A task that is still running after `automations.task_time_limit_minutes` reports what it has found so far; time spent waiting for your answer does not count. A task that a restart interrupts is not repeated; the heartbeat check picks it up.

Background tasks run on the Codex CLI through `codex app-server`. Name the git repositories a task may work in under `codex.workspaces`; “Add a timer command to Cara” then works in a worktree of its own on the branch `cara/task-<ID>` and commits there, so your checkout stays as it is. When Codex asks for an approval, such as running a command outside its sandbox, a Codex reviewer decides by risk; with `codex.approvals_reviewer: user`, Cara asks you aloud instead.

## Heartbeat

Every hour from 7:00 to 22:00, Cara runs a silent heartbeat check. She works through `HEARTBEAT.md`, where she notes what she promised to follow up on, and looks at reminders, routines and background tasks that failed or were missed.

The check never speaks: what you should know is kept as a notice that she mentions the next time you talk to her. Without checklist entries or failed runs, the check is skipped without calling the model. Ask her to pause the checks, for example until tomorrow morning, or set `heartbeat.schedule`.

## Rooms

The default setup uses one microphone and the selected speech output. To enable room routing, uncomment the `rooms` example in [cara.yml](../examples/cara.yml).

List each microphone in exactly one room. Give that room a `speech_output` for voice replies. A room can also have a `music_output` and a `hue_room`, and can receive commands from another room even if it has no microphone.

For example, from the office, “Play some jazz in the living room” uses the living room's music output and Cara confirms on the office speaker. “Lights off in here” addresses the office Hue room. Sonos music outputs use the speaker's configured IP. For local music outputs, use the Spotify Connect device name as the output name. “Tell the living room that dinner is ready” queues a spoken announcement there after the current conversation.

For a second microphone, set `audio.inputs` to a mapping of microphone IDs to devices on the Cara host. Part of a device's name is enough, such as `Yeti`, as long as it fits only one. Local speech outputs take the same kind of name as `device`. Without a name both follow the system default. PortAudio indices still work, as an input or `device_index`, but shift when devices come and go.

The microphone nearest to you owns the interaction, including follow-ups and interruptions. A wake word in another room can take over during an idle follow-up. “Here” follows the microphone. By default, a follow-up about a device keeps its previous target and people in different rooms share recent dialogue. [Voice ID](voice-id.md) isolates each spoken request.

### Several devices in one room

Give a microphone its own `speech_output` and Cara answers where you spoke. Microphones without one use the room's, as do announcements:

```yaml
audio:
  inputs: {desk: Jabra, corner: node}
rooms:
  office:
    name: Office
    speech_output: sonos
    music_output: sonos
    microphones:
      - {name: desk, speech_output: pc}
      - {name: corner, speech_output: sonos}
```

When several microphones hear the wake word, Cara compares how far it rises above each microphone's own background noise. A sensitive microphone across the room therefore does not win by being turned up. The log shows the measured values. A Sonos speaker does not share its built-in microphones, so place a microphone or a [node](#nodes) beside it.

### Headphones and other system defaults

A microphone set to null and a local output without a device follow the Windows default device, like other applications. Put on your headphones and Cara moves there within about a second, even while she speaks. Ask her which devices she is using to hear their names. A named device stays the same.

On Linux, PipeWire or PulseAudio moves the streams, and Cara cannot name the hardware.

Reminders and routines remember the room where they were requested unless another destination is specified. If that room's output is unavailable, the delivery fails and the scheduler records the failure. Restart Cara after changing room or device assignments.

### Talking over Sonos music

The wake word lowers music on the selected Sonos and the room's separate Sonos `music_output`, if any. Music stays low while Cara listens, including the follow-up window, and while she speaks. After a second of thinking or a gap between spoken updates, Cara lets music rise to 75% of the previous volume setting. At 40, for example, the temporary setting is 30. Cara restores 40 when she ducks the music again or the turn ends, unless someone moved the slider.

Set `thinking_volume_percent` on each Sonos output to change this. At 100 Cara uses only Sonos's temporary ducking. At lower values, a power loss or disconnection during a pause can leave the slider at the reduced setting.

When Sonos reports playback, Cara waits for local speech detection before forwarding microphone audio. Say the wake word to interrupt her during music, even with `barge_in: speech`. During thinking and playback the microphone contributes no room audio to the reply. Echo cancellation uses Cara's own audio as its reference. Spotify Connect streams directly to Sonos, so loud vocals can still sound like speech to the microphone.

## Room activity

Add `--extra presence` to your usual `uv sync` command. Put each sensor in its room in `~/.cara/cara.yml` and restart Cara. One sensor is enough to enable the voice host's Zigbee2MQTT listener.

```yaml
rooms:
  office:
    name: Office
    microphones: [local]
    speech_output: local
    sensors: {presence: office/desk}
  hall:
    name: Hall
    sensors: {motion: hall/pir}
  kitchen:
    name: Kitchen
    hue_room: Kitchen
    sensors:
      motion: kitchen/door
      presence:
        - {device: kitchen/counter, area: counter}
        - {device: "0x00158d0000000002", area: table}
```

Use the Zigbee2MQTT friendly name or a quoted IEEE address that survives a rename. Each device belongs to one room. Both `motion` and `presence` accept a single device or a list. Choose `motion` for a PIR and `presence` for a detector that can see a seated person, even if the device calls its reading `occupancy`. The optional area describes a spot within the room.

The shared connection defaults to `mqtt://localhost:1883`. Only add the settings you need to change.

```yaml
presence:
  broker: mqtt://homeserver:1883
  base_topic: zigbee2mqtt
  client_id: cara-presence
```

Use `mqtts://` for TLS and set `MQTT_USERNAME` and `MQTT_PASSWORD` in the environment if needed. Give Cara a unique client ID, read access to `zigbee2mqtt/#` and read/write access to its own `z2mify/sync/cara-presence` topic. Adjust those paths to match the base topic and client ID. Cara sends no Zigbee device commands. It can start while the broker is offline.

Cara keeps up to 12 recent events for 30 seconds in memory. A positive presence reading stays relevant for up to five minutes or until the detector clears. Replayed messages, repeated values and changes to unrelated properties do not count as new movement. With the Hue extra and a configured `hue_room`, Cara also notices the first lamp turning on and the last lamp turning off. Light changes alone never locate a person.

Cara estimates where the person who spoke last goes. Speaking places them in the microphone's room. They move once that room emptied and someone newly showed up in another room within 15 seconds. For example, the desk sensor clears, then the hall detects motion and the kitchen detects presence.

A presence sensor may clear up to 30 seconds after they left; Cara then takes the room that gained a person in the meantime. A room needs a sensor for Cara to notice someone leaving it. An outage ends the estimate, and so does a minute without any sign of them in a room that has no presence reading.

Sensors cannot tell people apart, so with several people at home the estimate is a best guess:

- A room that stays occupied keeps the person who spoke there.
- Motion in a room that someone already occupies counts for nobody.
- Someone who shows up after the speaker's room emptied is taken for the speaker before someone who showed up earlier.
- If two rooms gained a person at once, the estimate ends.
- Cara cannot see the speaker join someone under a presence sensor that already reports that person.

The next utterance from the same voice logs the predicted room, microphone room and whether they match. This compares against the microphone that heard the wake word, which can pick up speech through an open door.

A reply follows that estimate. If you ask something and walk on, the speaker you left stops and the `speech_output` of the room you enter resumes about a second earlier, so no words are lost. A room without a `speech_output`, such as a hall, leaves the reply where it is.

The wake word and the follow-up then listen on the new room's microphone. Announcements and reminders stay in their room. Set `presence.follow: false` to keep replies where they were asked for.

The next model step sees a short summary without speaker names or device addresses. Summaries can remain in conversation history and enabled traces. Observations never start a conversation or change where Cara sends reminders or controls devices. Explicit destinations and the microphone room keep their usual meaning.

### Trying it without sensors

`scripts/simulate_home.py` publishes what Zigbee2MQTT would publish for the sensors in `~/.cara/cara.yml`, so Cara follows you through rooms that have no sensor yet. Give the rooms made-up sensor names and outputs you own, start a broker and Cara, then type the rooms you walk into:

```sh
docker run --rm -p 1883:1883 eclipse-mosquitto mosquitto -c /mosquitto-no-auth.conf
uv run python scripts/simulate_home.py
```

Pass room ids to walk a fixed route, such as `office hall kitchen --pause 3`. `--clear-delay 20` keeps a presence sensor reporting for 20 seconds after you left, as real radars do. A step such as `ben:kitchen` moves a second person, whom the sensors cannot tell from you. The script refuses to publish where a real Zigbee2MQTT bridge is running.

## Nodes

Nodes share audio or cameras. Cara runs on one host.

1. Generate a token with `python -c "import secrets; print(secrets.token_urlsafe(32))"`. Add it under `nodes.tokens.<name>` in [cara.yml](../examples/cara.yml) and restart Cara. For audio, assign the node’s microphone and speaker to a room as shown there.
2. On the node, install Cara the same way and start it with the Cara host's address:

   ```sh
   CARA_NODE_TOKEN=... uv run python -m cara.devices.nodes ws://cara-host:8765 --name office
   ```

   `--input-device` and `--output-device` take part of a device's name when the system defaults are not the right ones.

Add `--camera "overhead=0:Workbench"` for `office.overhead`. Repeat with another name and index for more views. Add `--no-audio` for cameras alone. Set `camera: null` on a remote-only host. Both ends need this version for video.

Nodes cancel their own echo and reconnect automatically. They follow their system's default devices and tell Cara which hardware they use, so update both ends together. Lost video stays off until requested again.

The connection is not encrypted. Use it on your home network, or over a private network such as Tailscale or WireGuard when a node is elsewhere.

## Integrations

- **Hue lights**: for [music sync](hue.md), use BeatSync. For light commands, install [huego](https://github.com/mathisarends/huego) with `go install github.com/mathisarends/huego@v0.3.0` and put it on `PATH`. Run `huego setup` once and press the bridge's link button. For voice feedback, set `HUE_BRIDGE_IP` and `HUE_APP_KEY` to the printed `bridge_ip` and `app_key`.

  Ask Cara which lit lamps should breathe with her voice, or copy [the example rules](../examples/hue.yaml) to `~/.cara/hue.yaml`. For faster feedback, set `HUE_CLIENT_KEY` to the `client_key` from the same setup and create a Hue Entertainment area containing exactly those lamps.

  For a visual warning, use the [status light example](../examples/hue-conversation-light.yaml) in `~/.cara/hue.yaml` and set its target to a dedicated lamp. It dims from 25% to 5% during `timeout_warning`. Starting to speak restores the `listening` brightness. The lamp fades out at `idle` when you need the wake word again.
- **Sonos and Spotify**: install the `sonos` and `spogo` CLIs, put them on `PATH`, and run `spogo auth import` once.
- **Sunrise alarm**: set up `huego` as described for Hue lights, install [huerise](https://github.com/mathisarends/huerise) with `go install github.com/mathisarends/huerise@latest`, and copy [the bundle](../examples/bundles/sunrise) to `~/.cara/bundles/sunrise`. Ask Cara to enable the `sunrise` bundle; then she wakes you by fading in a Hue scene until your wake time.
- **Fitbit and Pixel Watch**: install [fitbitctl](https://github.com/mathisarends/fitbitctl) with `go install github.com/mathisarends/fitbitctl/cmd/fitbitctl@v0.1.0`, set up a [Google Health OAuth client](https://github.com/mathisarends/fitbitctl#configure-google-health), export `FITBITCTL_CLIENT_ID` and `FITBITCTL_CLIENT_SECRET` before starting Cara, and sign in once with `fitbitctl auth login --open`. Copy [the bundle](../examples/bundles/fitbit) to `~/.cara/bundles/fitbit` and ask Cara to enable the `fitbit` bundle; then she answers how you slept, how many steps you took or how your resting pulse developed.

## Tracing

To see which context Cara had in each turn and where time goes, she can trace every turn; [Development](development.md#tracing) describes what a trace holds and the turn log. Start [Arize Phoenix](https://arize.com/docs/phoenix), for example `docker run -d -p 6006:6006 -e PHOENIX_WORKING_DIR=/mnt/data -v phoenix-data:/mnt/data arizephoenix/phoenix:latest`, and set `tracing.endpoint: http://localhost:6006/v1/traces`.

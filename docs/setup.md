# Setup

The [README](../README.md) gets Cara running. This page covers the rest. Every setting lives in `~/.cara/cara.yml`; [the example](../examples/cara.yml) documents each one.

## Installing integrations

Each integration is an extra, so a home without Hue lights or a camera does not install their libraries:

| Extra        | For                                                  |
| ------------ | ---------------------------------------------------- |
| `camera`     | photos and recordings through the device camera      |
| `hue`        | Hue lights and lights that follow Cara's voice       |
| `local-commands` | German voice commands with a local Vosk model |
| `openai-live` | GPT-Live conversations over WebSocket or WebRTC |
| `presence`   | room activity from Zigbee2MQTT                       |
| `sonos`      | Sonos speakers as audio outputs                      |
| `spotify`    | fetching the listening history from Spotify          |
| `recordings` | voice recordings in an S3-compatible store           |
| `tracing`    | traces in Phoenix and the turn log                   |
| `speakers`   | local speaker identification                         |
| `all`        | everything above                                     |

```sh
uv sync --extra hue --extra sonos   # or: uv sync --all-extras
```

Camera, Hue and the Spotify fetch turn on when their extra is installed. A Sonos output, voice recordings, tracing or enrolled speakers in `~/.cara` without their extra stop Cara at startup with the command that installs it.

Background tasks need the [Codex CLI](https://developers.openai.com/codex/cli), logged in with `codex login`.

## Direct voice commands

Add shortcuts under `fast_path.rules` in `~/.cara/cara.yml`. Cara matches the complete final transcript from your configured recognizer. A single match runs without a language model turn. A successful command is silent and stays in the conversation for follow-ups. Ambiguous phrases and interruptions while Cara speaks stay with the agent.

```yaml
fast_path:
  rules:
    movie_time:
      action: hue.scene
      scene: Cinema
      phrases: [Movie time, Filmabend]
    moods:
      action: hue.scene
      phrases: ["Mood {scene}", "Set {scene} in the {room}"]
    hold_music:
      action: sonos.pause
      phrases: [Hold the music, Musik anhalten]
    stop: null
```

The [German defaults](../cara/settings/fast_path.yml) stay enabled unless you set `use_defaults: false` under `fast_path`. A new name like `hold_music` adds phrases alongside the default `pause` rule. Naming it `pause` replaces that entire rule. The example disables the default `stop` shortcut. Set `fast_path: null` to disable all shortcuts.

| Default rule names | Actions |
| --- | --- |
| `lights_on`, `lights_off`, `scene` | `hue.on`, `hue.off`, `hue.scene` |
| `pause`, `resume`, `next`, `stop` | `sonos.pause`, `sonos.resume`, `sonos.next`, `sonos.stop` |
| `louder`, `quieter` | `sonos.louder`, `sonos.quieter` |

By default a phrase targets the microphone's room. Include `{room}` to say the room's display name, or add `room: living_room` to a rule to target that configured room ID from anywhere. For `hue.scene`, use one `{scene}` per phrase to match discovered scene names, or set `scene` to a specific name. “Filmabend” above works wherever a Cinema scene exists.

Active plugins pick up rule changes on the next turn after reload. Invalid edits leave the last valid rules in use. Restart Cara after changing device routing, enabling plugins that were disabled at startup, or changing the local recognition model.

### Device routing

- Set `rooms.<id>.hue_room` to the Hue room name or ID. With the Hue extra and bridge credentials, Cara reads rooms and scenes at startup and every minute. Say “Licht an”, “Mach das Licht im Arbeitszimmer aus”, “Szene Lesen” or “Aktiviere die Szene Lesen im Arbeitszimmer”. An explicit room uses the name in `rooms.<id>.name`. Ambiguous phrases stay with the agent.
- Set `rooms.<id>.music_output` to a Sonos output. “Pause”, “Weiter”, “Stopp”, “Nächster Song”, “Lauter” and “Leiser” control that speaker. Without room routing, the selected Sonos output is used. “Spotify pausieren” and “Spotify weiter” control the current Sonos playback. They do not select a Spotify Connect device. Volume moves by ten points and a relative increase stops at 60.

### Speech recognition

For the German defaults, use a German-capable recognizer, for example `deepgram.stt_model: flux-general-multi` with `deepgram.stt_languages: [de]`. The cloud recognizer receives up to 24 scene phrases from the current room alongside your configured keyterms.

Each dynamic scene rule uses its first phrase without `{room}` as a hint. If that phrase has a prefix followed by `{scene}`, as in “Mood {scene}”, Cara can recover joined or split words. It also accepts one substituted letter in a name of at least nine letters when exactly one scene in the room fits.

To recognize short requests locally, install the `local-commands` extra alongside your other extras. Extract [vosk-model-small-de-0.15](https://alphacephei.com/vosk/models/vosk-model-small-de-0.15.zip) under `~/.cara/models/`. Add the following to `~/.cara/cara.yml` and restart Cara.

```yaml
fast_path:
  vosk_model: models/vosk-model-small-de-0.15
```

The path is relative to `~/.cara` or absolute. The decoder uses 16 kHz mono PCM16 and a vocabulary built from the current room and scene names. It waits for about 450 ms of silence.

A local match skips general speech recognition and the language model. Longer requests, low confidence and misses replay the buffered audio to your usual recognizer, which can add latency. General conversation and voice synthesis still need their configured providers. Optional voice recording applies to local commands as well.

## Voice and wake word

Cara ignores the retired `commands` section when loading older `cara.yml` files.

### GPT-Live

Run `uv sync --extra openai-live` alongside your extras. Set `OPENAI_API_KEY`, remove `openai_transcription`, add this section and restart.

```yaml
openai_live:
  model: gpt-live-1.2
  voice: juni
  transport: websocket
  speech_eagerness: medium
  acknowledgement_delay_ms: 400
```

GPT-Live uses WebSocket by default (`transport: webrtc` keeps WebRTC). Follow-ups share the room’s thread and call until `turn_taking.speech_start_timeout_seconds` expires. Cara detects reply endings from silence and logs final billable seconds.

`speech_eagerness` allows longer pauses (`low`) or quicker replies (`high`). `acknowledgement_delay_ms` delays automatic acknowledgements during delegated work. Live skips `fast_path`, speaker identification, recordings and separate acknowledgements. Only verbatim announcements need `DEEPGRAM_API_KEY`.

Try `uv run --extra openai-live python scripts/live_voice.py --microphone` with headphones (billable, no home tools or saved threads). Substitute `--attach SESSION_ID` for `--microphone` to handle client delegations from existing WebRTC or SIP calls. Share images only with consent.

### Separate recognition and synthesis

Choose an Aura or [Flux voice](https://developers.deepgram.com/docs/flux-tts/voices) with `deepgram.tts_model`, e.g. `flux-janine-de` for German or `flux-haley-en` for English. Try `voice_effect: metallic` for a synthetic tint.

For OpenAI speech recognition with Deepgram synthesis, add `openai_transcription: {}`. OpenAI's `gpt-transcribe` detects turn endings and transcribes speech.

On German recordings this reduced word errors from about 50 % to 11 % versus Flux, adding about two thirds of a second. It uses `OPENAI_API_KEY`, `deepgram.stt_keyterms` and Cara's last reply for context.

`eagerness` sets how soon OpenAI decides that you have finished; the `turn_taking` confidences and the early response apply to Flux only. `scripts/stt_experiment.py evaluate --openai gpt-transcribe` measures it on your own recordings.

**Acknowledgements** use a quick model (`acknowledgements.model`) to confirm requests while Cara works. Set `acknowledgements: null` to acknowledge only corrections.

### Wake word

Set `wake_word.wake_word` to `hey_jarvis` (default), `hey_mycroft`, `alexa`, `hey_marvin`, `hey_cara`, `ok_jarvis`, `hey_friday`, `alfred` or `mr_anderson`. Changes apply immediately. You can also ask Cara to switch. For `hey_cara`, set `wake_word.sensitivity` to about 0.8 to reduce false activations in [German speech](../cara/extensions/wake_word/resources/README.md).

After the wake word, Cara plays the Alexa wake tone while the microphone is already listening. To use your own cue, save a short 16-bit PCM WAV as `~/.cara/sounds/wake.wav` and restart Cara. The bundled recording comes from [Amazon’s Alexa Voice Service SDK](https://github.com/alexa/avs-device-sdk/blob/84aabe99d0205610dfd30fbd5be134c92fd332e9/ApplicationUtilities/Resources/Audio/include/Audio/Data/med_ui_wakesound.wav.h) (copyright 2019–2022 Amazon.com, Inc. or its affiliates).

**Threads**: Cara continues the latest thread until `threads.idle_hours` or `threads.day_starts_at` ends it. Each new conversation in it begins as a request of its own; earlier messages only serve as background where the user refers back to them.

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

List each microphone in exactly one room. Give that room a `speech_output` for voice replies. A room can also have a `music_output` and a `hue_room`, and can receive commands from another room even if it has no microphone. While you speak, the room's `music_output` lowers its music, even when the room's `speech_output` is another speaker, such as a speakerphone next to a Sonos.

For example, from the office, “Play some jazz in the living room” uses the living room's music output and Cara confirms on the office speaker. “Lights off in here” addresses the office Hue room. Sonos music outputs use the speaker's configured IP. For local music outputs, use the Spotify Connect device name as the output name. “Tell the living room that dinner is ready” queues a spoken announcement there after the current conversation.

For a second microphone, set `audio.inputs` to a mapping of microphone IDs to PortAudio input indices visible on the Cara host. A null index uses the system default. Local speech outputs can likewise specify a PortAudio `device_index`.

The first microphone to detect a wake word owns that interaction, including follow-ups and interruptions. A wake word in another room can take over during an idle follow-up. Enrolled speakers can continue their thread across rooms. Unidentified voices resume the thread for their room.

Reminders and routines remember the room where they were requested unless another destination is specified. If that room's output is unavailable, the delivery fails and the scheduler records the failure. Restart Cara after changing room or device assignments.

## Room activity

Add `--extra presence` to your usual `uv sync` command. Put each sensor in its room in `~/.cara/cara.yml` and restart Cara. One sensor is enough to enable the voice host's Zigbee2MQTT listener. Terminal chat never starts it.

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

Cara estimates where the person who spoke last goes, enrolled or not. Speaking places them in the microphone's room. They move once that room emptied and someone newly showed up in another room within 15 seconds. For example, the desk sensor clears, then the hall detects motion and the kitchen detects presence.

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

A node is another device that lends Cara its microphone and speaker, such as a Raspberry Pi in the office or a laptop in the living room. Cara herself keeps running in one place; a node only captures and plays audio and stays connected to her.

1. On the Cara host, give the node a name and a token under `nodes.tokens`, list its microphone under `audio.inputs` as `<name>: node` and its speaker under `audio.outputs` as `type: node`, and assign both to a room. The commented `nodes` example in [cara.yml](../examples/cara.yml) shows all three. Create a token with `python -c "import secrets; print(secrets.token_urlsafe(32))"` and restart Cara.
2. On the node, install Cara the same way and start it with the Cara host's address:

   ```sh
   CARA_NODE_TOKEN=... uv run python -m cara.extensions.nodes ws://cara-host:8765 --name office
   ```

   `--input-device` and `--output-device` take PortAudio device indices when the system defaults are not the right ones.

The node needs no API keys and no `cara.yml`. It cancels the echo of its own speaker before the audio leaves, and Cara listens for the wake word on what arrives. A node may connect after Cara started and reconnects after an outage. While it is away its microphone hears nothing, and speech sent to its speaker fails like any unavailable output.

The connection is not encrypted. Use it on your home network, or over a private network such as Tailscale or WireGuard when a node is elsewhere.

## Integrations

- **Hue lights**: for [music sync](hue.md), use BeatSync. For light commands, install [huego](https://github.com/mathisarends/huego) with `go install github.com/mathisarends/huego@v0.3.0` and put it on `PATH`. Run `huego setup` once and press the bridge's link button. For voice feedback, set `HUE_BRIDGE_IP` and `HUE_APP_KEY` to the printed `bridge_ip` and `app_key`.

  Ask Cara which lit lamps should breathe with her voice, or copy [the example rules](../examples/hue.yaml) to `~/.cara/hue.yaml`. For faster feedback, set `HUE_CLIENT_KEY` to the `client_key` from the same setup and create a Hue Entertainment area containing exactly those lamps.
- For a silent conversation-end signal, use the [status light example](../examples/hue-conversation-light.yaml) in `~/.cara/hue.yaml` and set its target to a dedicated lamp. It stays lit between turns and fades out when the wake word is required again.
- **Sonos and Spotify**: install the `sonos` and `spogo` CLIs, put them on `PATH`, and run `spogo auth import` once.
- **Listening history**: Spotify keeps only your last 50 played tracks, so Cara fetches them every 20 minutes and archives them in `~/.cara/listening.sqlite3`. Register an app in the [Spotify developer dashboard](https://developer.spotify.com/dashboard) with the redirect URI `http://127.0.0.1:8888/callback`, set `SPOTIFY_CLIENT_ID`, `SPOTIFY_CLIENT_SECRET` and `SPOTIFY_REDIRECT_URI`, and sign in once with `uv run python -m cara.extensions.listening_history login`. Set `listening_history.spotify_poll_minutes` to `null` to turn it off. Then ask “What was playing last night?” or “What do I like to listen to in the evening?”
- **Sunrise alarm**: set up `huego` as described for Hue lights, install [huerise](https://github.com/mathisarends/huerise) with `go install github.com/mathisarends/huerise@latest`, and copy [the bundle](../examples/bundles/sunrise) to `~/.cara/bundles/sunrise`. Ask Cara to enable the `sunrise` bundle; then she wakes you by fading in a Hue scene until your wake time.
- **Fitbit and Pixel Watch**: install [fitbitctl](https://github.com/mathisarends/fitbitctl) with `go install github.com/mathisarends/fitbitctl/cmd/fitbitctl@v0.1.0`, set up a [Google Health OAuth client](https://github.com/mathisarends/fitbitctl#configure-google-health), export `FITBITCTL_CLIENT_ID` and `FITBITCTL_CLIENT_SECRET` before starting Cara, and sign in once with `fitbitctl auth login --open`. Copy [the bundle](../examples/bundles/fitbit) to `~/.cara/bundles/fitbit` and ask Cara to enable the `fitbit` bundle; then she answers how you slept, how many steps you took or how your resting pulse developed.
- **Speaker identification**: enroll each person once, then start Cara with the extra:

  ```sh
  uv run --extra speakers python -m cara.extensions.speakers enroll Anna
  uv run --extra speakers python -m cara
  ```

## Voice recordings

To check how well Cara hears you and where the microphones work best, she can keep every turn in an S3-compatible store such as SeaweedFS or MinIO. Per turn she stores what the recognizer received, after echo cancellation, with its transcript, and what she said with its text: a WAV file and a JSON file each, under `<day>/<conversation>/<time>_<turn>_<user|assistant>`, and `<day>/<conversation>/conversation.wav` joins both sides of all turns to listen through.

Start a store, for example SeaweedFS:

```sh
docker run -d -p 8333:8333 -p 8888:8888 -e AWS_ACCESS_KEY_ID=cara -e AWS_SECRET_ACCESS_KEY=<secret> -e S3_BUCKET=cara-recordings -v seaweed-data:/data chrislusf/seaweedfs
```

Set `voice_recordings.endpoint: localhost:8333` and export the same keys as `RECORDINGS_S3_ACCESS_KEY` and `RECORDINGS_S3_SECRET_KEY`. With `voice_recordings.audio_url: http://localhost:8888/buckets/cara-recordings`, the audio links in traces open through SeaweedFS's filer without signed requests. The recordings contain everything said to Cara, so keep the store private.

## Tracing

To see which context Cara had in each turn and where time goes, she can trace every turn; [Development](development.md#tracing) describes what a trace holds and the turn log. Start [Arize Phoenix](https://arize.com/docs/phoenix), for example `docker run -d -p 6006:6006 -e PHOENIX_WORKING_DIR=/mnt/data -v phoenix-data:/mnt/data arizephoenix/phoenix:latest`, and set `tracing.endpoint: http://localhost:6006/v1/traces`.

# Setup

The [README](../README.md) gets Cara running. This page covers the rest. Every setting lives in `~/.cara/cara.yml`; [the example](../examples/cara.yml) documents each one.

## Installing integrations

Each integration is an extra, so a home without Hue lights or a camera does not install their libraries:

| Extra        | For                                                  |
| ------------ | ---------------------------------------------------- |
| `camera`     | photos and recordings through the device camera      |
| `hue`        | Hue lights and lights that follow Cara's voice       |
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

## Voice and wake word

Set `deepgram.tts_model` to choose a voice. The example uses `flux-janine-de` for German. Use `flux-haley-en` for English or keep an Aura voice. See the [Deepgram Flux voice catalog](https://developers.deepgram.com/docs/flux-tts/voices). Set `voice_effect: metallic` to give the voice a slightly synthetic, metallic tint.

Set `wake_word.wake_word` to choose the wake word: `hey_jarvis` (default), `hey_mycroft`, `alexa`, `hey_marvin`, or one of the community models `ok_jarvis`, `hey_friday`, `alfred` and `mr_anderson`. Cara picks up a change to that section while she runs, and she switches it herself when you ask her, for example “use Hey Friday as your wake word”.

After the wake word, Cara plays the Alexa wake tone while the microphone is already listening. To use your own cue, save a short 16-bit PCM WAV as `~/.cara/sounds/wake.wav` and restart Cara. The bundled recording comes from [Amazon’s Alexa Voice Service SDK](https://github.com/alexa/avs-device-sdk/blob/84aabe99d0205610dfd30fbd5be134c92fd332e9/ApplicationUtilities/Resources/Audio/include/Audio/Data/med_ui_wakesound.wav.h) (copyright 2019–2022 Amazon.com, Inc. or its affiliates).

**Acknowledgements**: while Cara works on a request, she says she is on it. A quick model (`acknowledgements.model`) writes a sentence for each request, such as “I'll check the rain.”, which is synthesized with the answer. `acknowledgements: null` acknowledges only corrections.

**Threads**: Cara continues the latest thread until `threads.idle_hours` or `threads.day_starts_at` ends it. Each new conversation in it begins as a request of its own; earlier messages only serve as background where the user refers back to them.

## Changing a request and background tasks

You can change a request while Cara is working. For example, ask her to look for trains to Hamburg, then add “Direct connections only.” While the search continues, Cara can briefly confirm what she understood in her own words. If the result is ready first, she answers directly with the updated constraint.

Work that takes longer does not block the conversation. Ask “Research thoroughly which heat pump suits our house, and tell me what the weather will be like” and Cara answers the weather at once while the research runs in the background. When it is done, she tells you the result in the room where you asked, as soon as nobody is speaking. Ask her what she is working on, how far a task is, or to stop it.

A running task can be changed: “Only models under 10,000 euros” reaches the research while it works. When the result depends on something only you can decide, the task asks you through Cara and waits up to `automations.task_question_wait_minutes` for your answer; without one it goes on with an assumption it names in its result. After a task has reported, a follow-up such as “Take a closer look at the second option” continues it with everything it found, for `automations.task_follow_up_hours` after its last work.

A task that is still running after `automations.task_time_limit_minutes` reports what it has found so far; time spent waiting for your answer does not count. A task that a restart interrupts is not repeated; the heartbeat check picks it up.

Background tasks run on the Codex CLI through `codex app-server`. Name the git repositories a task may work in under `codex.workspaces`; “Add a timer command to Cara” then works in a worktree of its own on the branch `cara/task-<ID>` and commits there, so your checkout stays as it is. When Codex asks for an approval, such as running a command outside its sandbox, a Codex reviewer decides by risk; with `codex.approvals_reviewer: user`, Cara asks you aloud instead.

## Heartbeat

Every hour from 7:00 to 22:00, Cara runs a silent heartbeat check. She works through `HEARTBEAT.md`, where she notes what she promised to follow up on, and looks at reminders, routines and background tasks that failed or were missed. The check never speaks: what you should know is kept as a notice that she mentions the next time you talk to her. Without checklist entries or failed runs, the check is skipped without calling the model. Ask her to pause the checks, for example until tomorrow morning, or set `heartbeat.schedule`.

## Rooms

The default setup uses one microphone and the selected speech output. To enable room routing, uncomment the `rooms` example in [cara.yml](../examples/cara.yml). List each microphone in exactly one room. Give that room a `speech_output` for voice replies. A room can also have a `music_output` and a `hue_room`, and can receive commands from another room even if it has no microphone.

For example, from the office, “Play some jazz in the living room” uses the living room's music output and Cara confirms on the office speaker. “Lights off in here” addresses the office Hue room. Sonos music outputs use the speaker's configured IP. For local music outputs, use the Spotify Connect device name as the output name. “Tell the living room that dinner is ready” queues a spoken announcement there after the current conversation.

For a second microphone, set `audio.inputs` to a mapping of microphone IDs to PortAudio input indices visible on the Cara host. A null index uses the system default. Local speech outputs can likewise specify a PortAudio `device_index`. The first microphone to detect a wake word owns that interaction, including follow-ups and interruptions. A wake word in another room can take over during an idle follow-up. Enrolled speakers can continue their thread across rooms. Unidentified voices resume the thread for their room.

Reminders and routines remember the room where they were requested unless another destination is specified. If that room's output is unavailable, the delivery fails and the scheduler records the failure. Restart Cara after changing room or device assignments.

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

## Direct commands

Frequent requests such as “louder”, “pause the music”, “lights off” or “what time is it?” can skip the model, so they take effect at once and always the same way. `commands.language` turns them on and names the language you give them in.

An utterance is a command only when it matches one of the command's phrases as a whole; everything else goes to the model, as does a command that fails. The phrases come from the pack for that language ([de](../cara/extensions/phrase_commands/packs/de.yml), [en](../cara/extensions/phrase_commands/packs/en.yml)), which explains their syntax. Add phrases of your own, or a pack for another language, in `~/.cara/commands.<language>.yml`: it has the same form and extends the shipped pack, where mappings merge and lists replace.

- **Volume and music** (pause, continue, previous track) act on the room's `music_output` and otherwise on the output Cara speaks through; music control needs a Sonos output. Skipping ahead stays with the model, which can start new music when the queue runs out.
- **Lights**, such as “lights off”, “brighter” or “lights to 40 percent”, switch and dim the room's `hue_room` and need the `hue` extra and a room in `rooms`.

A command says nothing unless its pack entry has a `reply`, never opens a follow-up turn, and is left to the model while you speak over a response. The thread keeps what you said and what was done.

## Integrations

- **Hue lights** use `HUE_BRIDGE_IP` and `HUE_APP_KEY` from `uv run hueify setup`. Ask Cara which lit lamps should breathe with her voice, or copy [the example rules](../examples/hue.yaml) to `~/.cara/hue.yaml`. For faster feedback, set the matching `HUE_CLIENT_KEY` and create a Hue Entertainment area containing exactly those lamps.
- For a silent conversation-end signal, use the [status light example](../examples/hue-conversation-light.yaml) in `~/.cara/hue.yaml` and set its target to a dedicated lamp. It stays lit between turns and fades out when the wake word is required again.
- **Sonos and Spotify**: install the `sonos` and `spogo` CLIs, put them on `PATH`, and run `spogo auth import` once.
- **Listening history**: Spotify keeps only your last 50 played tracks, so Cara fetches them every 20 minutes and archives them in `~/.cara/listening.sqlite3`. Register an app in the [Spotify developer dashboard](https://developer.spotify.com/dashboard) with the redirect URI `http://127.0.0.1:8888/callback`, set `SPOTIFY_CLIENT_ID`, `SPOTIFY_CLIENT_SECRET` and `SPOTIFY_REDIRECT_URI`, and sign in once with `uv run python -m cara.extensions.listening_history login`. Set `listening_history.spotify_poll_minutes` to `null` to turn it off. Then ask “What was playing last night?” or “What do I like to listen to in the evening?”
- **Sunrise alarm**: install [huerise](https://github.com/mathisarends/huerise) with `go install github.com/mathisarends/huego@v0.3.0` and `go install github.com/mathisarends/huerise@latest`, pair it once with `huego setup`, and copy [the bundle](../examples/bundles/sunrise) to `~/.cara/bundles/sunrise`. Ask Cara to enable the `sunrise` bundle; then she wakes you by fading in a Hue scene until your wake time.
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

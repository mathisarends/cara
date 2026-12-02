# Cara

Cara runs a Harnessed agent with a configurable model and plugins. Cara listens for “Hey Mycroft”, streams a confirmed utterance from Deepgram Flux to the model and speaks the response using Deepgram Aura.

## Run

Set `OPENAI_API_KEY` and `DEEPGRAM_API_KEY` in the launch environment. Connect a microphone and a playback device, then run from the repository root.

```sh
uv run python -m cara
```

Speak during a response to interrupt it. The follow-up listening window opens when playback finishes. Press Ctrl+C to quit.

## Local speaker identification

Enroll each participant once. Speak a different sentence during each of the three five-second microphone recordings.

```sh
uv run --extra speakers python -m cara.speakers enroll Mathis
uv run --extra speakers python -m cara.speakers identify
uv run --extra speakers python -m cara
```

The first enrollment downloads a checksum-verified 30 MB speaker model. The standalone commands run locally without API keys. Enrollment stores the name and a voice embedding in `~/.cara/speakers/voices.sqlite3`. You can also pass one or more 16 kHz mono PCM16 WAV files after the enrollment name, or one WAV after `identify`.

Once enrolled, Cara logs the speaker name or `unknown` at the end of each utterance, including follow-ups. Plugins can read the match from `UserSpeechEnded.speaker`. The matcher uses up to the last twelve seconds of input and requires at least one second of detected speech. It rejects weak or ambiguous matches. This version labels one speaker per utterance. Everyone still shares the same conversation and memory.

To reproduce the synthetic voice test on Windows with the German OneCore voices Hedda, Stefan and Katja installed, set `$env:CARA_TEST_SPEAKERS = '1'` in PowerShell and run `uv run --extra speakers pytest tests/speakers`. The test uses a temporary enrollment directory.

## Configuration

Set the model, plugins and their options in [composition.py](cara/composition.py). Move any settings from an existing YAML profile to the corresponding constructor there. The default composition uses local audio devices, echo cancellation, and `InterruptOnSpeech`.

- Set the wake word in `WakeWordSettings` and the speech-start timeout in `SpokenConversation`. The timeout stops counting once speech begins.
- Use `InterruptOnWakeWord()` in place of `InterruptOnSpeech` to interrupt with the wake word. Remove the interruption plugin to disable barge-in.
- For Sonos playback, set `device_factory = SonosDeviceFactory(settings)` in the composition. Create `settings` with `SonosSettings(ip_address="…")` and import both classes from `cara.sonos`. Cara lowers background playback on the speaker while listening, including during follow-ups and interruptions, and releases it when capture ends.
- Add `Earcons()` from `cara.earcons` to the runtime plugins to play sounds for voice events. `EchoCancellation` is enabled in the default runtime plugins.
- Use `SpeechToText()` and `TextToSpeech()` from `cara.speech` for live transcription and speech synthesis. The default composition configures both on one `Deepgram` client. Set `stt_model` or `tts_model` on `Deepgram` to select which roles it supplies. With `stt_model="flux-general-multi"`, pass `language_hints=["de", "en"]` to give Flux language hints.

A speech provider plugin owns its client and registers either or both factories from `cara.speech.ports`. `STREAMING_STT_FACTORY` receives the microphone sample rate and returns a Vocalbin `StreamingSpeechToText` handle. `INCREMENTAL_TTS_FACTORY` receives the playback sample rate and returns a Vocalbin `IncrementalTextToSpeech` handle configured for raw mono PCM16. A Cartesia provider can use `client.stt(sample_rate=...)` and `client.tts(..., output_format=RawOutputFormat(sample_rate=...))`.

With Sonos and a separate microphone, Cara uses the PCM it sends to the speaker as the echo reference. It matches that audio against the microphone to track network delay and room reflections. At the default 16 kHz microphone rate, WebRTC AEC3 suppresses echo and a parallel adaptive filter helps preserve a quieter person speaking over playback. Wake word detection, barge-in and speech recognition use the cleaned microphone signal and its remaining similarity to playback. Audio from other apps on the speaker would need its own playback reference.

The default reference history is eight seconds. Cara allows up to four seconds of queued audio ahead of real time, leaving the other half available for speaker delay. For a speaker with a larger prebuffer or a longer delay, increase `EchoCancellationSettings(reference_history_seconds=...)` accordingly.

## Hue activity lights

Set `HUE_BRIDGE_IP` and `HUE_APP_KEY` in Cara's environment. To pair a new bridge, run `uv run python -c "from hueify.onboarding import setup; setup()"` and follow the link-button prompt.

Ask Cara “Lass die Schreibtischlampe beim Wake Word kurz aufblenden” or edit `~/.cara/hue.yaml` directly. Cara's [Hue activity skill](cara/skills/hue-activity/SKILL.md) explains how to edit `hue.yaml` with the standard filesystem tools. Their workspace is `~/.cara`. The runtime reads and validates the YAML on each mapped voice event. A missing file, an omitted event or an empty list leaves the lights alone.

For manual setup, copy [the example rules](examples/hue.yaml) to `~/.cara/hue.yaml` and replace the example UUIDs with resource IDs from your bridge. Each `target`, `scene`, or entry in `lights` can pair a readable `label` with an `id`. Cara uses the ID, so renaming a lamp, room, or scene in the Hue app keeps the rule working. A bare UUID or exact Hue name also works. To look up IDs, run `uv run --with "hueify[cli]" hueify --plain light list`, using `room list` or `scene list` for the other resources.

Use `action: scene` with the room in `target` and the saved scene in `scene`. Add a `lights` list to any room action to limit it to those lamps. For a filtered scene, each selected lamp receives its own stored settings. Omitting `lights` uses the full room action. An empty list skips it. Save `{}` to disable all activity lighting.

## Compose an agent

`CaraAgent` takes a Harnessed model object or provider string. The composition passes `harnessed.Plugin` instances through two arguments. Use `runtime_plugins` for capabilities that start with the application and `plugins` for capabilities that mount with each conversation. A conversation plugin can expose a model tool with `@tool`.

The default composition includes `WebSearch`. The tool returns titles, URLs and snippets from Exa, Parallel, Firecrawl or Keenable. It rotates across these providers without API keys. If a provider becomes unavailable, the search continues with the next provider. After 60 seconds the affected provider can serve one recovery probe.

Cara also includes weather, local time and persistent memory.

- `Weather` returns current conditions and a three-day forecast for coordinates, with daily highs and lows in °C. It tries [Open-Meteo](https://open-meteo.com/) first, then [wttr.in](https://wttr.in/) if the first provider is unavailable. Both use the same circuit breaker as web search.
- `Memory` reads and writes three Markdown files in `~/.cara/memory/`. `User.md` holds the user profile, preferences, and device location. `Memory.md` holds durable notes. `Soul.md` sets Cara's persona and speaking style at the start of each conversation. Cara reads the profile and notes as needed. If the device location is unknown, Cara asks for the town or postcode and saves it in `User.md`. An existing `location.txt` remains the location fallback until `User.md` is saved.
- `Clock` returns the current date, weekday, time, UTC offset and timezone. It uses the host's timezone by default and also accepts an IANA timezone such as `Europe/Berlin`.

For a question like “Wann schließt der MediaMarkt heute?”, Cara can combine the locality and local date with web search to check the relevant branch's published hours. Custom agents select these tools through their plugin list.

Conversation plugins can bring skills through `skills()` and MCP connections through `mcp_servers()`. Each follows the plugin's activation. Cara installs both Harnessed extras, so these plugins can use `Skill.from_dir(...)` for on-disk skills and `MCP.http(...)` or `MCP.stdio(...)` for MCP servers. See the [Harnessed skills guide](https://github.com/mathisarends/harnessed/blob/v0.31.0/docs/guides/skills.md) and the [MCP guide](https://github.com/mathisarends/harnessed/blob/v0.31.0/docs/guides/mcp.md).

Pass `harnessed.experimental.Extensions(directory)` as a plugin to let the model load, replace and unload Python plugins in the running conversation. Their instructions join the system prompt while mounted. Extensions execute in Cara's process with its privileges. See the [Harnessed extensions guide](https://github.com/mathisarends/harnessed/blob/v0.31.0/docs/guides/extensions.md).

Runtime plugins own devices, recognition and synthesis connections, wake word detection and interruption policies. Each capability keeps its plugin entry point beside its implementation, such as the listener and activation source in [wake_word/](cara/wake_word/). Cara can discard an inactive conversation while keeping its devices available for the next wake word.

The voice control loop serializes changes of speaker. At barge-in it stops playback, cancels and drains the current model run, records that playback may be incomplete and listens again from the triggering microphone frame. Completed tool results remain in the conversation. Text deltas feed phrase buffering and synthesis. Tool activity travels through typed lifecycle hooks, and reasoning and tool payloads stay out of playback.

## Docker tool workspace

The default composition gives Cara a persistent Linux workspace for command-line tools. Start a local Docker Engine or Docker Desktop in Linux container mode to use it. Cara starts the container on the first workspace request. Voice, memory and other tools can run with Docker offline.

The Linux AMD64 and ARM64 images include `spoti` 0.3.0 for Spotify, `huego` 0.3.0 for Philips Hue and `sonos` 0.3.6 for Sonos. Cara can find their guides with `workspace_skills`. The Sonos guide comes from [OpenClaw's sonoscli skill](https://github.com/openclaw/openclaw/blob/43ba2666b8646cc94fec162de43bbfc94b2bd180/skills/sonoscli/SKILL.md). Spotify authorization and Hue bridge pairing use the container's persistent home directory. A matching skill in `/workspace/skills` or executable in `/workspace/bin` takes precedence over its bundled copy.

For example, place an audio file in `~/.cara/tools/workspace/` and ask Cara to convert it to MP3 and save the procedure. Cara can install the Debian `ffmpeg` package, run it against the file, write a script under `scripts/` and describe it in `skills/<name>/SKILL.md`. The skill file uses YAML frontmatter with a matching `name` and a `description`. The `workspace_skills` tool can discover and load it immediately, including in a later conversation.

- `install_packages` adds Debian packages to the environment. The host builds and starts a candidate image, waits for current commands to finish and saves the accepted package list in `~/.cara/tools/packages.json`. A failed build leaves the current environment available. Docker reuses the local image on restart.
- `run_command` runs an argument list and returns output and exit status. `start_command` returns an ID for a background or interactive process. Use `list_commands`, `read_command`, `write_command` and `terminate_command` across conversation changes. Each command has a deadline of up to ten minutes and 16 KiB of captured output. Shutting down Cara ends active jobs.
- For a standalone CLI, place its executable in `/workspace/bin`. Python CLIs can use `python -m pip install --user`. Both install locations are on the container's `PATH` and persist with the workspace.
- The worker runs as an unprivileged user with a read-only root filesystem and network access. Its writable workspace is the dedicated host directory above. Docker control stays on the host. Files in the workspace survive container replacement and Cara restarts.

To exercise package installation, interactive stdin, rebuild failure recovery and saved-skill reuse with real Docker, set `CARA_TEST_DOCKER=1` and run `uv run --locked pytest tests/test_tool_workspace.py`.

## Development

Run the offline suite with `uv run --python 3.14 pytest tests`. It exercises the voice runtime with simulated devices and providers, including the embedded agent loop with a real tool plugin.

Run `uv run --locked pytest tests/echo_cancellation` for the offline acoustic stress tests. They exercise burst delivery, delay jumps, independent device clocks, speaker clipping and room reflections. The double-talk case checks how much of a known second voice survives and reaches the default echo gate.

The [product vision](vision.md) describes Cara?s longer-term goals. The [standalone Hermes ACP example](examples/hermes_acp_chat.py) can still be run independently. The implementation before the rewrite is archived at the tag `archive/pre-rewrite-2026-10-30`.

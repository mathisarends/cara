# Cara

Cara runs a Harnessed agent with a configurable model and plugins. Cara listens for “Hey Mycroft”, streams a confirmed utterance from Deepgram Flux to the model and speaks the response using Deepgram Aura.

## Run

Set `OPENAI_API_KEY` and `DEEPGRAM_API_KEY` in the launch environment. To run on your Codex subscription instead of the OpenAI API, sign in once with `codex login` and choose a `codex-` model, as described under [Models](#models). Connect a microphone and a playback device, then run from the repository root.

```sh
uv run python -m cara
```

Speak during a response to interrupt it. The follow-up listening window opens when playback finishes. Press Ctrl+C to quit.

## Local speaker identification

Enroll each participant once. Speak a different sentence during each of the three five-second microphone recordings.

```sh
uv run --extra speakers python -m cara.extensions.speakers enroll Mathis
uv run --extra speakers python -m cara.extensions.speakers identify
uv run --extra speakers python -m cara
```

The first enrollment downloads a checksum-verified 30 MB speaker model. The standalone commands run locally without API keys. Enrollment stores the name and a voice embedding in `~/.cara/speakers/voices.sqlite3`. You can also pass one or more 16 kHz mono PCM16 WAV files after the enrollment name, or one WAV after `identify`.

Once enrolled, Cara logs the speaker name or `unknown` at the end of each utterance, including follow-ups. Plugins can read the match from `UserSpeechEnded.speaker`. The matcher uses up to the last twelve seconds of input and requires at least one second of detected speech. It rejects weak or ambiguous matches. This version labels one speaker per utterance. Everyone still shares the same conversation and memory.

To reproduce the synthetic voice test on Windows with the German OneCore voices Hedda, Stefan and Katja installed, set `$env:CARA_TEST_SPEAKERS = '1'` in PowerShell and run `uv run --extra speakers pytest tests/speakers`. The test uses a temporary enrollment directory.

## Configuration

The agent, voice loop and shared audio and speech contracts live in the root of [cara/](cara/). Device adapters, speech providers and optional capabilities live in [extensions/](cara/extensions/).

Set the model, plugins and their options in [composition.py](cara/composition.py). Move any settings from an existing YAML profile to the corresponding constructor there. The default composition uses the local microphone, the outputs listed in `cara.yml`, echo cancellation, and `InterruptOnSpeech`.

- Set the wake word in `WakeWordSettings` and the speech-start timeout in `SpokenConversation`. The timeout stops counting once speech begins.
- Use `InterruptOnWakeWord()` in place of `InterruptOnSpeech` to interrupt with the wake word. Remove the interruption plugin to disable barge-in.
- List the outputs Cara can speak through under `audio` in `~/.cara/cara.yml`, as shown in [the example](examples/cara.yml). Each entry picks a strategy with `type`: `local` plays through the host's default sound device, `sonos` streams clips to a Sonos speaker at `ip_address`. Cara opens the `default` output at startup and every other one when it is first used, so an unreachable speaker does not stop her. With `list_audio_outputs` and `switch_audio_output` she changes the output when asked; the switch applies to the next audio she plays and lasts until she restarts. `get_output_volume` and `set_output_volume` read and change the volume of the current or a named output. While listening, Cara lowers background playback on a Sonos output she speaks through and releases it when capture ends. A new strategy implements `AudioOutputFactory` from `cara.audio`, adds its settings to `AnyAudioOutputSettings` in [settings.py](cara/settings.py) and maps them to its factory in the composition.
- Sonos fetches each clip from Cara over HTTP on a random port. In Docker, run the container with host networking, and set `local_host` to the host's LAN address if Cara picks the wrong interface.
- Add `Earcons()` from `cara.extensions.earcons` to the runtime plugins to play sounds for voice events. `EchoCancellation` is enabled in the default runtime plugins.
- Use `SpeechToText()` and `TextToSpeech()` from `cara.speech` for live transcription and speech synthesis. The default composition configures both on one `Deepgram` client. Set `stt_model` or `tts_model` on `Deepgram` to select which roles it supplies. With `stt_model="flux-general-multi"`, pass `language_hints=["de", "en"]` to give Flux language hints.

A speech provider plugin owns its client and registers either or both factories from `cara.speech.ports`. `STREAMING_STT_FACTORY` receives the microphone sample rate and returns a Vocalbin `StreamingSpeechToText` handle. `INCREMENTAL_TTS_FACTORY` receives the playback sample rate and returns a Vocalbin `IncrementalTextToSpeech` handle configured for raw mono PCM16. A Cartesia provider can use `client.stt(sample_rate=...)` and `client.tts(..., output_format=RawOutputFormat(sample_rate=...))`.

With Sonos and a separate microphone, Cara uses the PCM it sends to the speaker as the echo reference. It matches that audio against the microphone to track network delay and room reflections. At the default 16 kHz microphone rate, WebRTC AEC3 suppresses echo and a parallel adaptive filter helps preserve a quieter person speaking over playback. Wake word detection, barge-in and speech recognition use the cleaned microphone signal and its remaining similarity to playback. Audio from other apps on the speaker would need its own playback reference.

The default reference history is eight seconds. Cara allows up to four seconds of queued audio ahead of real time, leaving the other half available for speaker delay. For a speaker with a larger prebuffer or a longer delay, increase `EchoCancellationSettings(reference_history_seconds=...)` accordingly.

## Hue activity lights

Set `HUE_BRIDGE_IP` and `HUE_APP_KEY` in Cara's environment. To pair a new bridge, run `uv run python -c "from hueify.onboarding import setup; setup()"` and follow the link-button prompt.

Ask Cara “Lass die Schreibtischlampe beim Wake Word kurz aufblenden” or edit `~/.cara/hue.yaml` directly. Cara's [Hue activity skill](examples/skills/hue-activity/SKILL.md) explains how to edit `hue.yaml` with the standard filesystem tools. Their workspace is `~/.cara`. The runtime reads and validates the YAML on each mapped voice event. A missing file, an omitted event or an empty list leaves the lights alone.

For manual setup, copy [the example rules](examples/hue.yaml) to `~/.cara/hue.yaml` and replace the example UUIDs with resource IDs from your bridge. Each `target`, `scene`, or entry in `lights` can pair a readable `label` with an `id`. Cara uses the ID, so renaming a lamp, room, or scene in the Hue app keeps the rule working. A bare UUID or exact Hue name also works. To look up IDs, run `uv run hueify --plain light list`, using `room list` or `scene list` for the other resources.

Use `action: scene` with the room in `target` and the saved scene in `scene`. Add a `lights` list to any room action to limit it to those lamps. For a filtered scene, each selected lamp receives its own stored settings. Omitting `lights` uses the full room action. An empty list skips it. Save `{}` to disable all activity lighting.

## Compose an agent

`CaraAgent` takes a Harnessed model object or provider string. The composition passes `harnessed.Plugin` instances through two arguments. Use `runtime_plugins` for capabilities that start with the application and `plugins` for capabilities that mount with each conversation. A conversation plugin can expose a model tool with `@tool`.

The default composition includes `WebSearch`. The tool returns titles, URLs and snippets from Exa, Parallel, Firecrawl or Keenable. It rotates across these providers without API keys. If a provider becomes unavailable, the search continues with the next provider. After 60 seconds the affected provider can serve one recovery probe.

Cara also includes weather, local time and persistent memory.

- `Weather` returns current conditions and a three-day forecast for coordinates, with daily highs and lows in °C. It tries [Open-Meteo](https://open-meteo.com/) first, then [wttr.in](https://wttr.in/) if the first provider is unavailable. Both use the same circuit breaker as web search.
- `Memory` loads four Markdown files from the workspace root `~/.cara` into the system prompt: `SOUL.md` (persona and speaking style), `TOOLS.md` (notes about the home's devices, such as which speaker or lamp belongs to which room), `USER.md` (profile, preferences, and device location) and `MEMORY.md` (durable facts and decisions). Everyone shares one `USER.md`. Cara changes the files with the filesystem tools and marks each entry as said or inferred. If the device location is unknown, Cara asks for the town or postcode and saves it in `USER.md`.
- `Dreaming` consolidates memory once a night, after `dreaming.dreams_at` in `cara.yml` (03:00 by default). A model without tools reads what you said in the threads since the last dream and proposes entries for `USER.md` and `MEMORY.md`. Cara checks each proposal before writing it. It must be one line marked said or inferred and cite your messages. It may replace an existing entry only with something you said. Cara never merges, shortens or deletes entries. She appends every change, with the messages behind it, to `DREAMS.md`. If a memory file changes during the dream, nothing is written and she tries again the next night. Messages from automations do not count. When Cara was not running at the time, she dreams at the next start. `dreaming.json` records how far the last dream got. To dream right away, for example to try it out, run `uv run python -m cara.extensions.memory --hours 24`.
- `Clock` returns the current date, weekday, time, UTC offset and timezone. It uses the host's timezone by default and also accepts an IANA timezone such as `Europe/Berlin`.
- `Camera` lets Cara look through the device camera when you ask “Was ist das hier?”. `take_photo` opens the camera for one photo and closes it again, so it stays off in between, and shows her an overview of the photo. `zoom_photo` shows a region of that photo at full resolution, for small text or details. To watch you do something, such as “Schau mal zu, wie ich das zusammenbaue”, `start_recording` records in the background, also after the conversation ends, until Cara calls `stop_recording` when you are done or ask what she saw. The recording reads every frame the camera delivers but keeps only frames that differ visibly, so a still scene costs one picture and memory stays at a few megabytes however long things move. `stop_recording` shows her up to six numbered moments that differ most on one image, and `zoom_photo` with a moment number looks at one at full resolution. A recording nobody ends stops after `max_recording_seconds`. Choose the camera, the requested resolution and the recording limit under `camera` in `cara.yml`. Photos and recordings stay in the conversation's history in `threads.sqlite3`, like any other message.

For a question like “Wann schließt der MediaMarkt heute?”, Cara can combine the locality and local date with web search to check the relevant branch's published hours. Custom agents select these tools through their plugin list.

Conversation plugins can bring MCP connections through `mcp_servers()`. Each follows the plugin's activation. Cara installs the Harnessed MCP extra, so these plugins can use `MCP.http(...)` or `MCP.stdio(...)` for MCP servers. See the [MCP guide](https://github.com/mathisarends/harnessed/blob/v0.31.0/docs/guides/mcp.md).

Pass `harnessed.experimental.Extensions(directory)` as a plugin to let the model load, replace and unload Python plugins in the running conversation. Their instructions join the system prompt while mounted. Extensions execute in Cara's process with its privileges. See the [Harnessed extensions guide](https://github.com/mathisarends/harnessed/blob/v0.31.0/docs/guides/extensions.md).

Runtime plugins own devices, recognition and synthesis connections, wake word detection and interruption policies. Each capability keeps its plugin entry point beside its implementation, such as the listener and activation source in [wake_word/](cara/extensions/wake_word/). Cara can discard an inactive conversation while keeping its devices available for the next wake word.

The voice control loop serializes changes of speaker. At barge-in it stops playback, cancels and drains the current model run, records that playback may be incomplete and listens again from the triggering microphone frame. Completed tool results remain in the conversation. Text deltas feed phrase buffering and synthesis. Tool activity travels through typed lifecycle hooks, and reasoning and tool payloads stay out of playback.

Voice requests can start with a short, contextual acknowledgement such as “Ich schau nach dem Regen in Köln.” The default runtime uses the listed GPT-6 Luna on the startup model's provider with reasoning effort `none`. If that Luna is absent or its effort list excludes `none`, feedback is disabled. The plugin sends the final transcript in a separate request while the conversation runs. Quick answers take priority. Reminders skip the acknowledgement.

During longer work, such as a research across many tool calls, `ProgressUpdates` keeps the user informed. When a turn has run for 15 seconds without the user hearing anything from Cara, the next model request carries a `<nudge>` asking for one short sentence about what she is doing right now, alongside her next tool calls. The silence starts again with each step whose text the user hears. The nudge joins only that request and never the thread history. Pass `ProgressUpdates(silence=timedelta(seconds=...))` to change the interval.

## Models

Set `language: de` for German or `language: en` for English in `~/.cara/cara.yml` and restart Cara. Use a lowercase two-letter language code for replies, reminders and spoken acknowledgements. If omitted, Cara follows the user's language. This setting controls model instructions. The Deepgram synthesis voice is configured separately in the runtime.

List the models Cara may run on under `llms` in `~/.cara/cara.yml`, as in [the example](examples/cara.yml), and name the one she starts with as `default`. Each entry has a `name`, a Pydantic AI `model` identifier, its `max_context_window` in tokens, the `compact_at` token count at which Cara compacts older history, and an optional `description`. `reasoning_efforts` lists the efforts Cara may choose for the model, and `reasoning_effort` names the one she starts with. Cara stops at startup on an effort that is not listed, a duplicate, or an effort that Pydantic AI's profile of the model rejects, such as `none` for GPT-6.2 Sol or any effort for a model that does not reason. Efforts work with `openai:` and `openai-codex:` models; leave both fields out to let the provider decide. Without a list Cara offers GPT-6.2 Sol, GPT-6.1 Terra and GPT-6 Luna, each through the OpenAI API (`openai:`) and through the Codex subscription (`openai-codex:`), all at reasoning effort `low`, and starts on `gpt-6-luna` through the OpenAI API.

`ModelSwitching` gives Cara two tools. `list_models` shows the models with their reasoning efforts and marks the current one. `switch_model` takes a model `name`, a `reasoning_effort` or both, and applies from the next model request on, until Cara restarts. Without an effort the new model starts at its configured one; without a name only the effort of the current model changes. An effort the model does not list is refused, and Cara keeps running as before. The switch also applies to routines. Compaction follows the current model: it summarizes older history once the input plus the reserved output reaches that model's `compact_at` tokens (200,000 for every default model), so Cara does not fill a million-token window.

`openai-codex:` models use the Codex CLI login in `~/.codex/auth.json` (`CODEX_HOME` moves it). Refresh tokens work only once, so when Cara refreshes the login she writes the new tokens back to that file and keeps the Codex CLI signed in. A model is built when Cara first selects it, so a missing API key or Codex login only stops a switch to that model.

## Threads and the system prompt

Cara stores her conversations as threads in `~/.cara/threads.sqlite3` through `aiosqlite`. A voice conversation continues the latest thread, also after a restart, unless that thread is over. By default a thread is over after four hours without activity or once 04:00 local time has passed since its last message. Compaction summarizes older history once the input reaches 80% of the current model's context window.

Set both rules under `threads` in `~/.cara/cara.yml`, as in [the example](examples/cara.yml). A missing file keeps the defaults, and an invalid one stops Cara at startup. Quote the time: YAML reads an unquoted `4:00` as a number. Set a rule to `null` to disable it. With both disabled, Cara always continues the latest thread.

`ThreadHistory` gives Cara four tools. `new_thread` starts a fresh thread with the next turn, for example when the user changes the topic. `search_threads` finds messages in all threads through a SQLite FTS5 trigram index, so "Lampe" also matches "Schreibtischlampe". `list_threads` lists recent threads with their opening message, and `read_thread` reads one in order. Threads keep every message, including history that compaction has summarized.

The system prompt is rendered once each time the session opens, so every model request in a voice conversation sends the same system text. Fixed instructions come first, followed by the workspace files from the most stable to the most changeable: `SOUL.md`, `TOOLS.md`, `USER.md`, `MEMORY.md`. Harnessed appends the skill catalog last. A file Cara edits during a conversation reaches the prompt when the next voice conversation opens. That keeps the prompt prefix stable for the provider's prompt cache.

## Reminders and routines

`AutomationTools` lets Cara schedule automations, and the `Automations` runtime plugin carries them out while Cara runs. They are stored in `~/.cara/automations.sqlite3`, so they survive restarts.

- `remind` schedules a one-time reminder, either `in_minutes` or `at` a local ISO time. The tool returns the resolved time, which Cara confirms. When the reminder is due, Cara starts a turn in the current thread and speaks first. If the user is still talking or Cara is answering, the reminder waits until the voice session is free. Afterwards Cara listens for a reply as after any answer.
- `schedule_routine` repeats an instruction on a five-field cron schedule in an IANA time zone, by default the device's. Each run is an isolated turn in a fresh session that no thread records, so its tool calls stay out of the conversation. Cara then tells the user the result in the current thread.
- `list_automations` and `cancel_automation` show and cancel them.

Prompts from the scheduler start with `[Automation]`, so the model and the thread history can tell them from the user's words. A run is marked as started before it begins, so a run interrupted by a crash is never repeated. A reminder that fell due while Cara was not running is still delivered up to 12 hours late and mentions the delay; after that it counts as missed. Set the grace period as `catch_up_hours` under `automations` in `cara.yml`. A routine run that is more than five minutes late is skipped, and the routine moves on to its next time.

## Skills

Skills are files in the workspace, not code. Cara loads every folder in `~/.cara/skills` that contains a `SKILL.md`, whose frontmatter `name` must match the folder name. The catalog is read when a conversation opens, so a skill that is added or changed reaches Cara with the next conversation. Because the folder is part of her workspace, Cara can read and edit her skills with the filesystem tools. Cara creates an empty folder at startup; copy [the example skills](examples/skills) into it to begin:

```
cp -r examples/skills/. ~/.cara/skills/
```

See the [Harnessed skills guide](https://github.com/mathisarends/harnessed/blob/v0.31.0/docs/guides/skills.md) for the file format.

## Device skills

The device skills come without dedicated model tools. Each skill explains a command-line program, and `Commands` runs exactly those programs through `run_command`: [`hueify`](examples/skills/hue-lights/SKILL.md) for Hue lights, [`sonos`](examples/skills/sonos/SKILL.md) for Sonos speakers and [`spogo`](examples/skills/spotify/SKILL.md) for Spotify. Every other program is rejected. `hueify` installs with Cara. Install `sonos` and `spogo` separately, put them on `PATH`, and import Spotify's browser cookies once with `spogo auth import`. Cara records which speaker or lamp belongs to which room in `TOOLS.md`.

## Development

Run the offline suite with `uv run --python 3.14 pytest tests`. It exercises the voice runtime with simulated devices and providers, including the embedded agent loop with a real tool plugin.

Run `uv run --locked pytest tests/echo_cancellation` for the offline acoustic stress tests. They exercise burst delivery, delay jumps, independent device clocks, speaker clipping and room reflections. The double-talk case checks how much of a known second voice survives and reaches the default echo gate.

The [product vision](vision.md) describes Cara?s longer-term goals. The [standalone Hermes ACP example](examples/hermes_acp_chat.py) can still be run independently. The implementation before the rewrite is archived at the tag `archive/pre-rewrite-2026-10-30`.

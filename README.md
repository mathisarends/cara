# Cara

**A voice-first personal assistant for your home: wake her up, talk naturally, and she remembers, looks things up, controls your lights, speakers and music, and follows through on reminders and routines.**

Cara runs on your own machine with a microphone and a speaker. Say “Hey Mycroft”, ask your question and she answers out loud. You can interrupt her at any time, keep talking without repeating the wake word, and pick up a conversation where you left it, even after a restart. Over time she learns who you are and what matters to you, and she keeps that knowledge in plain Markdown files you can read and correct.

Cara is built on [Harnessed](https://github.com/mathisarends/harnessed), so the model, the tools and the devices are all plugins you can swap, remove or extend.

- [What Cara can do](#what-cara-can-do)
- [Quick start](#quick-start)
- [Configuration](#configuration)
- [Features in detail](#features-in-detail)
- [Extending Cara](#extending-cara)
- [Development](#development)

## What Cara can do

| | Capability | Try saying |
| --- | --- | --- |
| 🗣️ | **Natural voice conversation** with wake word, barge-in, follow-up questions without the wake word, and a short spoken acknowledgement while she works | “Hey Mycroft, how long will it rain in Cologne?” |
| 🔎 | **Web search** across several free providers, combined with your location and the local date | “When does the electronics store in town close today?” |
| 🌦️ | **Weather** with current conditions and a three-day forecast | “Do I need an umbrella tomorrow?” |
| 🕒 | **Date, time and time zones** | “What time is it in Tokyo?” |
| ⏰ | **Reminders and routines** that survive restarts | “Remind me in 20 minutes to take out the laundry.” · “Every weekday at 7, tell me the weather.” |
| 🧠 | **Long-term memory** in readable Markdown files, consolidated every night | “Remember that I'm vegetarian.” |
| 💬 | **Conversation history** with full-text search across all past threads | “What did we say about the desk lamp last week?” |
| 💡 | **Philips Hue lights**, plus lights that react while Cara listens, thinks and speaks | “Dim the living room to 30 percent.” · “Flash the desk lamp when I say the wake word.” |
| 🔊 | **Sonos speakers and audio outputs**: speak through any room, change volume, duck music while you talk | “Answer through the living room speaker.” |
| 🎵 | **Spotify** playback | “Play my focus playlist.” |
| 📷 | **Camera**: take a photo, zoom in on details, or watch you do something | “What is this?” · “Watch how I put this together.” |
| 👥 | **Speaker identification** of enrolled voices, fully local (logged and available to plugins) | Enroll Anna and Ben once, and each utterance is labelled with who spoke. |
| 🔁 | **Model switching** between fast and more capable models, on the OpenAI API or a Codex subscription | “Switch to the most capable model.” |
| 🧩 | **Skills** she can read and edit herself, plus MCP servers and Python plugins | “Write yourself a skill for my morning routine.” |

Cara answers in German or English, or in whatever language you speak to her. The default voice is German.

### Where Cara is heading

Cara aims to become a persistent personal agent that follows you through the house: you speak through a room's microphone, she answers through that room's speaker, and she carries the conversation from room to room. The [product vision](vision.md) describes the longer-term goals, including room-aware device routing and delegating work to subagents.

## Quick start

**You need:** [uv](https://docs.astral.sh/uv/), Python 3.14, a microphone, a speaker, a [Deepgram](https://deepgram.com/) API key, and either an OpenAI API key or a Codex subscription.

1. Set the API keys in the environment Cara starts from:

   ```sh
   export OPENAI_API_KEY=...
   export DEEPGRAM_API_KEY=...
   ```

   To use your Codex subscription instead of the OpenAI API, sign in once with `codex login` and choose a `codex-` model (see [Models](#models)).

2. Optionally copy the example settings and skills into Cara's workspace `~/.cara`:

   ```sh
   mkdir -p ~/.cara/skills
   cp examples/cara.yml ~/.cara/cara.yml
   cp -r examples/skills/. ~/.cara/skills/
   ```

3. Start Cara from the repository root:

   ```sh
   uv run python -m cara
   ```

4. Say **“Hey Mycroft”** and ask something. Speak while she answers to interrupt her. After she finishes, she keeps listening for a follow-up for a few seconds. Press Ctrl+C to quit.

## Configuration

Everything Cara knows and stores lives in her workspace `~/.cara`:

| File | Purpose |
| --- | --- |
| `cara.yml` | Settings: language, models, audio outputs, threads, automations, dreaming, camera. See [the example](examples/cara.yml). Every setting is optional; a missing file keeps the defaults, an invalid one stops Cara at startup. |
| `SOUL.md` | Cara's persona and speaking style |
| `USER.md` | Your profile, preferences and location |
| `MEMORY.md` | Durable facts and decisions |
| `TOOLS.md` | Notes about your home's devices, such as which speaker or lamp belongs to which room |
| `DREAMS.md` | A log of every change the nightly memory consolidation made |
| `hue.yaml` | Which lights react to voice events |
| `skills/` | Skills Cara loads, one folder per skill |
| `threads.sqlite3` | All conversations |
| `automations.sqlite3` | Reminders and routines |
| `speakers/voices.sqlite3` | Enrolled voices for speaker identification |

Cara can read and edit these files herself, so most changes work by simply asking her. Code-level options such as the wake word, the plugin list or the voice are set in [composition.py](cara/composition.py).

### Language

Set `language: de` for German or `language: en` for English in `cara.yml` and restart Cara. The lowercase two-letter code applies to replies, reminders and spoken acknowledgements. If omitted, Cara follows the user's language. This setting controls the model instructions; the Deepgram synthesis voice is configured separately in the composition.

### Models

List the models Cara may run on under `llms` in `cara.yml` and name the one she starts with as `default`. Each entry has:

- `name`: how you and Cara refer to the model
- `model`: a Pydantic AI identifier. `openai:<model>` bills `OPENAI_API_KEY`, `openai-codex:<model>` uses the Codex CLI login.
- `max_context_window`: the most tokens the model accepts
- `compact_at`: the token count at which Cara summarizes older history
- `description` (optional)
- `reasoning_efforts` and `reasoning_effort` (optional): the efforts Cara may choose and the one she starts with

Without a list, Cara offers GPT-6.2 Sol, GPT-6.1 Terra and GPT-6 Luna, each through the OpenAI API and through the Codex subscription, all at reasoning effort `low`, and starts on `gpt-6-luna` through the OpenAI API.

Cara stops at startup on an effort that is not listed, a duplicate, or one that Pydantic AI's profile of the model rejects, such as `none` for GPT-6.2 Sol or any effort for a model that does not reason. Efforts work with `openai:` and `openai-codex:` models; leave both fields out to let the provider decide.

Ask Cara to switch models or reasoning effort at any time. Her `list_models` tool shows the models and marks the current one; `switch_model` takes a `name`, a `reasoning_effort` or both, and applies from the next model request until Cara restarts. Without an effort the new model starts at its configured one; without a name only the effort changes. The switch also applies to routines. Compaction follows the current model: older history is summarized once the input plus the reserved output reaches that model's `compact_at` (200,000 tokens for every default model), so Cara does not fill a million-token window.

`openai-codex:` models use the Codex CLI login in `~/.codex/auth.json` (`CODEX_HOME` moves it). Refresh tokens work only once, so when Cara refreshes the login she writes the new tokens back to that file and keeps the Codex CLI signed in. A model is built when Cara first selects it, so a missing API key or Codex login only stops a switch to that model.

### Wake word and interruptions

- Set the wake word in `WakeWordSettings` and the speech-start timeout in `SpokenConversation`. The timeout stops counting once speech begins.
- By default any speech interrupts Cara (`InterruptOnSpeech`). Use `InterruptOnWakeWord()` instead to interrupt only with the wake word, or remove the interruption plugin to disable barge-in.
- Add `Earcons()` from `cara.extensions.earcons` to the runtime plugins to play sounds for voice events.

## Features in detail

### Conversations

A voice conversation continues the latest thread, also after a restart, unless that thread is over. By default a thread is over after four hours without activity or once 04:00 local time has passed since its last message, so each morning starts fresh. Change both rules under `threads` in `cara.yml`. Quote the time, because YAML reads an unquoted `4:00` as a number. Set a rule to `null` to disable it; with both disabled, Cara always continues the latest thread.

Cara can manage her threads herself:

- `new_thread` starts a fresh thread with the next turn, for example when you change the topic.
- `search_threads` finds messages in all threads through a SQLite FTS5 trigram index, so “Lampe” also matches “Schreibtischlampe”.
- `list_threads` lists recent threads with their opening message, and `read_thread` reads one in order.

Threads keep every message, including history that compaction has summarized.

**Spoken acknowledgements.** A voice request can start with a short, contextual acknowledgement such as “Ich schau nach dem Regen in Köln.” while the actual answer is being prepared. The default runtime uses the listed GPT-6 Luna on the startup model's provider with reasoning effort `none`; if that model is absent or its effort list excludes `none`, acknowledgements are disabled. Quick answers take priority, and reminders skip the acknowledgement.

**Progress updates.** During longer work, such as research across many tool calls, `ProgressUpdates` keeps you informed. When a turn has run for 15 seconds without you hearing anything, the next model request asks Cara for one short sentence about what she is doing right now, alongside her next tool calls. The silence starts again with each step you hear. The nudge joins only that request and never the thread history. Pass `ProgressUpdates(silence=timedelta(seconds=...))` to change the interval.

### Memory and dreaming

`Memory` loads `SOUL.md`, `TOOLS.md`, `USER.md` and `MEMORY.md` from `~/.cara` into the system prompt. Cara changes the files with her filesystem tools and marks each entry as *said* or *inferred*, so you can always tell what you told her from what she concluded. If she does not know where the device is, she asks for the town or postcode and saves it in `USER.md`. Everyone in the household shares one `USER.md`.

Once a night, after `dreaming.dreams_at` in `cara.yml` (03:00 by default), Cara **dreams**: a model without tools reads what you said in the threads since the last dream and proposes entries for `USER.md` and `MEMORY.md`. Cara checks each proposal before writing it:

- It must be one line, marked said or inferred, and cite your messages.
- It may replace an existing entry only with something you said.
- Cara never merges, shortens or deletes entries.
- Messages from automations do not count.

Every change, with the messages behind it, is appended to `DREAMS.md`. If a memory file changes during the dream, nothing is written and she tries again the next night. If Cara was not running at the time, she dreams at the next start. `dreaming.json` records how far the last dream got. To dream right away, for example to try it out, run:

```sh
uv run python -m cara.extensions.memory --hours 24
```

The system prompt is rendered once each time a conversation opens: fixed instructions first, then the workspace files from the most stable to the most changeable (`SOUL.md`, `TOOLS.md`, `USER.md`, `MEMORY.md`), then the skill catalog. A file Cara edits during a conversation reaches the prompt with the next voice conversation. That keeps the prompt prefix stable for the provider's prompt cache.

### Reminders and routines

Reminders and routines are stored in `~/.cara/automations.sqlite3` and survive restarts.

- **Reminders** (`remind`) fire once, either in a number of minutes or at a local time. Cara confirms the resolved time. When the reminder is due, she speaks first in the current thread. If you are still talking or she is answering, the reminder waits until the voice session is free. Afterwards she listens for a reply as after any answer.
- **Routines** (`schedule_routine`) repeat an instruction on a cron schedule in an IANA time zone, by default the device's. Each run is an isolated turn in a fresh session, so its tool calls stay out of the conversation. Cara then tells you the result in the current thread.
- `list_automations` and `cancel_automation` show and cancel them.

Prompts from the scheduler start with `[Automation]`, so the model and the thread history can tell them from your words. A run is marked as started before it begins, so a run interrupted by a crash is never repeated. A reminder that fell due while Cara was not running is still delivered up to 12 hours late and mentions the delay; after that it counts as missed. Set the grace period as `catch_up_hours` under `automations` in `cara.yml`. A routine run that is more than five minutes late is skipped, and the routine moves on to its next time.

### Knowledge tools

- **Web search** returns titles, URLs and snippets from Exa, Parallel, Firecrawl or Keenable, without API keys. It rotates across these providers; if one becomes unavailable, the search continues with the next, and after 60 seconds the affected provider can serve one recovery probe.
- **Weather** returns current conditions and a three-day forecast with daily highs and lows in °C. It tries [Open-Meteo](https://open-meteo.com/) first, then [wttr.in](https://wttr.in/), with the same circuit breaker as web search.
- **Clock** returns the current date, weekday, time, UTC offset and time zone. It uses the host's time zone by default and accepts any IANA time zone such as `Europe/Berlin`.

These combine naturally: for “Wann schließt der MediaMarkt heute?”, Cara uses your locality and the local date with web search to check the relevant branch's published hours.

### Camera

Ask “Was ist das hier?” and Cara takes a photo. `take_photo` opens the camera for one photo and closes it again, so it stays off in between. `zoom_photo` shows a region of that photo at full resolution, for small text or details.

To watch you do something, such as “Schau mal zu, wie ich das zusammenbaue”, `start_recording` records in the background, also after the conversation ends, until Cara calls `stop_recording` when you are done or ask what she saw. The recording keeps only frames that differ visibly, so a still scene costs one picture and memory stays at a few megabytes however long things move. `stop_recording` shows her up to six numbered moments that differ most on one image, and `zoom_photo` with a moment number looks at one at full resolution. A recording nobody ends stops after `max_recording_seconds`.

Choose the camera, the requested resolution and the recording limit under `camera` in `cara.yml`. Photos and recordings stay in the conversation's history in `threads.sqlite3`, like any other message.

### Audio outputs and Sonos

List the outputs Cara can speak through under `audio` in `cara.yml`, as shown in [the example](examples/cara.yml). Each entry picks a strategy with `type`:

- `local` plays through the host's default sound device.
- `sonos` streams clips to a Sonos speaker at `ip_address`.

Cara opens the `default` output at startup and every other one when it is first used, so an unreachable speaker does not stop her. Ask her to switch outputs (`list_audio_outputs`, `switch_audio_output`) or change the volume (`get_output_volume`, `set_output_volume`). A switch applies to the next audio she plays and lasts until she restarts. While listening, Cara lowers background playback on a Sonos output she speaks through and releases it when capture ends.

Sonos fetches each clip from Cara over HTTP on a random port. In Docker, run the container with host networking, and set `local_host` to the host's LAN address if Cara picks the wrong interface.

**Echo cancellation** lets you talk over Cara even when she plays through a Sonos speaker and listens through a separate microphone. She uses the audio she sends to the speaker as the echo reference and matches it against the microphone to track network delay and room reflections. At the default 16 kHz microphone rate, WebRTC AEC3 suppresses echo, and a parallel adaptive filter helps preserve a quieter person speaking over playback. Wake word detection, barge-in and speech recognition all use the cleaned signal. Audio from other apps on the speaker would need its own playback reference.

The default reference history is eight seconds. Cara allows up to four seconds of queued audio ahead of real time, leaving the other half available for speaker delay. For a speaker with a larger prebuffer or a longer delay, increase `EchoCancellationSettings(reference_history_seconds=...)` accordingly.

### Smart home: Hue, Sonos and Spotify

Device control works through [skills](#skills) rather than dedicated model tools. Each skill explains a command-line program, and Cara runs exactly those programs through `run_command`; every other program is rejected.

| Device | Program | Skill |
| --- | --- | --- |
| Philips Hue lights | `hueify` (installed with Cara) | [hue-lights](examples/skills/hue-lights/SKILL.md) |
| Sonos speakers | `sonos` | [sonos](examples/skills/sonos/SKILL.md) |
| Spotify | `spogo` | [spotify](examples/skills/spotify/SKILL.md) |

Install `sonos` and `spogo` separately and put them on `PATH`. Import Spotify's browser cookies once with `spogo auth import`. Cara records which speaker or lamp belongs to which room in `TOOLS.md`.

### Hue activity lights

Lights can show what Cara is doing: pulse a lamp on the wake word, switch a room to a scene while she thinks, fade in while she speaks.

1. Set `HUE_BRIDGE_IP` and `HUE_APP_KEY` in Cara's environment. To pair a new bridge, run `uv run python -c "from hueify.onboarding import setup; setup()"` and follow the link-button prompt.
2. Ask Cara, for example “Lass die Schreibtischlampe beim Wake Word kurz aufblenden”. Her [Hue activity skill](examples/skills/hue-activity/SKILL.md) explains how to edit `~/.cara/hue.yaml`.

The runtime reads and validates `hue.yaml` on each mapped voice event. A missing file, an omitted event or an empty list leaves the lights alone. Save `{}` to disable all activity lighting.

For manual setup, copy [the example rules](examples/hue.yaml) to `~/.cara/hue.yaml` and replace the example UUIDs with resource IDs from your bridge. Each `target`, `scene` or entry in `lights` can pair a readable `label` with an `id`. Cara uses the ID, so renaming a lamp, room or scene in the Hue app keeps the rule working. A bare UUID or exact Hue name also works. To look up IDs, run `uv run hueify --plain light list`, or `room list` and `scene list` for the other resources.

Use `action: scene` with the room in `target` and the saved scene in `scene`. Add a `lights` list to any room action to limit it to those lamps; each selected lamp then receives its own stored scene settings. Omitting `lights` uses the full room action, and an empty list skips it.

### Speaker identification

Cara can tell enrolled household members apart by their voice, fully locally. Enroll each person once; speak a different sentence during each of the three five-second recordings:

```sh
uv run --extra speakers python -m cara.extensions.speakers enroll Anna
uv run --extra speakers python -m cara.extensions.speakers identify
uv run --extra speakers python -m cara
```

The first enrollment downloads a checksum-verified 30 MB speaker model. The standalone commands run without API keys. Enrollment stores the name and a voice embedding in `~/.cara/speakers/voices.sqlite3`. You can also pass one or more 16 kHz mono PCM16 WAV files after the enrollment name, or one WAV after `identify`.

Once someone is enrolled, Cara logs the speaker name or `unknown` at the end of each utterance, including follow-ups, and plugins can read the match from `UserSpeechEnded.speaker`. The matcher uses up to the last twelve seconds of input, requires at least one second of detected speech, and rejects weak or ambiguous matches. This version labels one speaker per utterance; everyone still shares the same conversation and memory.

### Skills

Skills are files in the workspace, not code. Cara loads every folder in `~/.cara/skills` that contains a `SKILL.md` whose frontmatter `name` matches the folder name. The catalog is read when a conversation opens, so a new or changed skill reaches Cara with the next conversation. Because the folder is part of her workspace, Cara can read and write her own skills. She creates an empty folder at startup; copy [the example skills](examples/skills) into it to begin:

```sh
cp -r examples/skills/. ~/.cara/skills/
```

See the [Harnessed skills guide](https://github.com/mathisarends/harnessed/blob/v0.31.0/docs/guides/skills.md) for the file format.

## Extending Cara

### How Cara is put together

The agent, the voice loop and the shared audio and speech contracts live in the root of [cara/](cara/). Device adapters, speech providers and optional capabilities live in [cara/extensions/](cara/extensions/), each with its plugin entry point beside its implementation, such as the listener and activation source in [wake_word/](cara/extensions/wake_word/). [composition.py](cara/composition.py) wires everything together: the model, the plugins and their options.

`CaraAgent` takes a Harnessed model object or provider string and two kinds of `harnessed.Plugin`:

- `runtime_plugins` start with the application and own devices, recognition and synthesis connections, wake word detection and interruption policies. Cara can discard an inactive conversation while keeping its devices available for the next wake word.
- `plugins` mount with each conversation. A conversation plugin can expose a model tool with `@tool`.

The voice control loop serializes changes of speaker. At barge-in it stops playback, cancels and drains the current model run, records that playback may be incomplete and listens again from the triggering microphone frame. Completed tool results remain in the conversation. Text deltas feed phrase buffering and synthesis. Tool activity travels through typed lifecycle hooks, and reasoning and tool payloads stay out of playback.

### Speech providers

Use `SpeechToText()` and `TextToSpeech()` from `cara.speech` for live transcription and speech synthesis. The default composition configures both on one `Deepgram` client, with Flux for recognition and Aura for synthesis. Set `stt_model` or `tts_model` on `Deepgram` to select which roles it supplies. With `stt_model="flux-general-multi"`, pass `language_hints=["de", "en"]` to give Flux language hints.

A speech provider plugin owns its client and registers either or both factories from `cara.speech.ports`. `STREAMING_STT_FACTORY` receives the microphone sample rate and returns a Vocalbin `StreamingSpeechToText` handle. `INCREMENTAL_TTS_FACTORY` receives the playback sample rate and returns a Vocalbin `IncrementalTextToSpeech` handle configured for raw mono PCM16. A Cartesia provider, for example, can use `client.stt(sample_rate=...)` and `client.tts(..., output_format=RawOutputFormat(sample_rate=...))`.

### Audio outputs

A new output strategy implements `AudioOutputFactory` from `cara.audio`, adds its settings to `AnyAudioOutputSettings` in [settings.py](cara/settings.py) and maps them to its factory in the composition.

### MCP servers and live Python plugins

Conversation plugins can bring MCP connections through `mcp_servers()`; each follows the plugin's activation. Cara installs the Harnessed MCP extra, so these plugins can use `MCP.http(...)` or `MCP.stdio(...)`. See the [MCP guide](https://github.com/mathisarends/harnessed/blob/v0.31.0/docs/guides/mcp.md).

Pass `harnessed.experimental.Extensions(directory)` as a plugin to let the model load, replace and unload Python plugins in the running conversation. Their instructions join the system prompt while mounted. Extensions execute in Cara's process with its privileges. See the [Harnessed extensions guide](https://github.com/mathisarends/harnessed/blob/v0.31.0/docs/guides/extensions.md).

## Development

Run the offline suite, which exercises the voice runtime with simulated devices and providers, including the embedded agent loop with a real tool plugin:

```sh
uv run --python 3.14 pytest tests
```

Run the offline acoustic stress tests for echo cancellation. They exercise burst delivery, delay jumps, independent device clocks, speaker clipping and room reflections, and the double-talk case checks how much of a known second voice survives and reaches the default echo gate:

```sh
uv run --locked pytest tests/echo_cancellation
```

To reproduce the synthetic speaker identification test on Windows with the German OneCore voices Hedda, Stefan and Katja installed, set `$env:CARA_TEST_SPEAKERS = '1'` in PowerShell and run `uv run --extra speakers pytest tests/speakers`. The test uses a temporary enrollment directory.

The [standalone Hermes ACP example](examples/hermes_acp_chat.py) can still be run independently. The implementation before the rewrite is archived at the tag `archive/pre-rewrite-2026-10-30`.

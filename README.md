# Cara

Cara is a voice assistant for your home. Say “Hey Mycroft”, ask something and she answers out loud. You can interrupt her, ask follow-up questions without the wake word, and continue a conversation later, also after a restart. She remembers what matters to you in plain Markdown files you can read and correct.

Cara is built on [Harnessed](https://github.com/mathisarends/harnessed), so the model, tools and devices are plugins you can swap or extend. The [product vision](vision.md) describes where she is heading.

## What Cara can do

- **Talk naturally**: wake word, barge-in, follow-up questions and a short spoken acknowledgement while she works
- **Look things up**: web search, weather, date and time
- **Remember**: long-term memory that she consolidates every night, and searchable conversation history
- **Know your taste**: an archive of what you played on Spotify, which she can search and summarize into a profile of your music and listening times
- **Follow through**: one-time reminders and recurring routines that survive restarts, plus an hourly silent check of what she promised to keep an eye on
- **Work in the background**: she hands off longer work such as thorough research or a change to one of your repositories to [Codex](https://developers.openai.com/codex), stays available while it runs and reports back when it is done
- **Control your home**: Philips Hue lights, Sonos speakers and Spotify, plus lights that react while she listens, thinks and speaks
- **See**: take a photo, zoom in on details, or watch you do something
- **Recognize voices**: local speaker identification for enrolled household members
- **Grow**: switch between models, write and maintain her own skills, run programs in a shell, and enable bundles that add skills, MCP servers and tools while she runs

She answers in German or English.

You can change a request while Cara is working. For example, ask her to look
for trains to Hamburg, then add “Direct connections only.” While the search
continues, Cara can briefly confirm what she understood in her own words. If
the result is ready first, she answers directly with the updated constraint.

Work that takes longer does not block the conversation. Ask “Recherchier mal
gründlich, welche Wärmepumpe zu unserem Haus passt, und sag mir, wie das Wetter
wird” and Cara answers the weather at once while the research runs in the
background. When it is done, she tells you the result in the room where you
asked, as soon as nobody is speaking. Ask her what she is working on, how far
a task is, or to stop it.

A running task can be changed: “Nur Geräte unter 10.000 Euro” reaches the
research while it works. When the result depends on something only you can
decide, the task asks you through Cara and waits up to
`automations.task_question_wait_minutes` for your answer; without one it goes
on with an assumption it names in its result. After a task has reported, a
follow-up such as “Schau dir die zweite Option genauer an” continues it with
everything it found, for `automations.task_follow_up_hours` after its last work.

A task that is still running after `automations.task_time_limit_minutes`
reports what it has found so far; time spent waiting for your answer does not
count. A task that a restart interrupts is not repeated; the heartbeat check
picks it up.

Background tasks run on the Codex CLI through `codex app-server`. Name the git
repositories a task may work in under `codex.workspaces`; “Bau in Cara einen
Timer-Befehl ein” then works in a worktree of its own on the branch
`cara/task-<ID>` and commits there, so your checkout stays as it is. When Codex
asks for an approval, such as running a command outside its sandbox, a Codex
reviewer decides by risk; with `codex.approvals_reviewer: user`, Cara asks you
aloud instead.

## Setup

You need [uv](https://docs.astral.sh/uv/), Python 3.14, a microphone, a speaker, a [Deepgram](https://deepgram.com/) API key, and either an OpenAI API key or a Codex subscription. Background tasks need the [Codex CLI](https://developers.openai.com/codex/cli), logged in with `codex login`.

1. Set the API keys:

   ```sh
   export DEEPGRAM_API_KEY=...
   export OPENAI_API_KEY=...   # or run `codex login` and pick a codex- model
   ```

2. Copy the example settings and skills into Cara's workspace:

   ```sh
   mkdir -p ~/.cara/skills
   cp examples/cara.yml ~/.cara/cara.yml
   cp -r examples/skills/. ~/.cara/skills/
   ```

   [cara.yml](examples/cara.yml) documents every setting: language, models, audio outputs such as Sonos speakers, threads, reminders, memory and camera. All settings are optional.

3. Install the integrations your home has. Each is an extra, so a home
   without Hue lights or a camera does not install their libraries:

   | Extra        | For                                                  |
   | ------------ | ---------------------------------------------------- |
   | `camera`     | photos and recordings through the device camera      |
   | `hue`        | Hue lights that follow Cara's voice                  |
   | `sonos`      | Sonos speakers as audio outputs                      |
   | `spotify`    | fetching the listening history from Spotify          |
   | `recordings` | voice recordings in an S3-compatible store           |
   | `tracing`    | traces in Phoenix and the turn log                   |
   | `speakers`   | local speaker identification                         |
   | `all`        | everything above                                     |

   ```sh
   uv sync --extra hue --extra sonos   # or: uv sync --all-extras
   ```

   Camera, Hue and the Spotify fetch turn on when their extra is installed.
   A Sonos output, voice recordings, tracing or enrolled speakers in
   `~/.cara` without their extra stop Cara at startup with the command that
   installs it.

4. Start Cara:

   ```sh
   uv run python -m cara
   ```

Set `deepgram.tts_model` in `~/.cara/cara.yml` to choose a voice. The example uses
`flux-janine-de` for German. Use `flux-haley-en` for English or keep an Aura voice.
See the [Deepgram Flux voice catalog](https://developers.deepgram.com/docs/flux-tts/voices).
Set `voice_effect: metallic` to give the voice a slightly synthetic, metallic tint.

Set `wake_word.wake_word` to choose the wake word: `hey_jarvis` (default),
`hey_mycroft`, `alexa`, `hey_marvin`, or one of the community models `ok_jarvis`,
`hey_friday`, `alfred` and `mr_anderson`. Cara picks up a change to that section while she
runs, and she switches it herself when you ask her, for example “use Hey
Friday as your wake word”.

After the wake word, Cara plays the Alexa wake tone while the microphone is
already listening. To use your own cue, save a short 16-bit PCM WAV as
`~/.cara/sounds/wake.wav` and restart Cara. The bundled recording comes from
[Amazon’s Alexa Voice Service SDK](https://github.com/alexa/avs-device-sdk/blob/84aabe99d0205610dfd30fbd5be134c92fd332e9/ApplicationUtilities/Resources/Audio/include/Audio/Data/med_ui_wakesound.wav.h)
(copyright 2019–2022 Amazon.com, Inc. or its affiliates).

### Rooms

The default setup uses one microphone and the selected speech output. To enable
room routing, uncomment the `rooms` example in [cara.yml](examples/cara.yml).
List each microphone in exactly one room. Give that room a `speech_output` for
voice replies. A room can also have a `music_output` and a `hue_room`, and can
receive commands from another room even if it has no microphone.

For example, from the office, “Spiel Jazz im Wohnzimmer” uses the living room's
music output and Cara confirms on the office speaker. “Hier das Licht aus”
addresses the office Hue room. Sonos music outputs use the speaker's configured
IP. For local music outputs, use the Spotify Connect device name as the output name.
“Sag im Wohnzimmer, dass das Essen fertig ist” queues a spoken announcement
there after the current conversation.

For a second microphone, set `audio.inputs` to a mapping of microphone IDs to
PortAudio input indices visible on the Cara host. A null index uses the system
default. Local speech outputs can likewise specify a PortAudio `device_index`.
The first microphone to detect a wake word owns that interaction, including
follow-ups and interruptions. A wake word in another room can take over during
an idle follow-up. Enrolled speakers can continue their thread across rooms.
Unidentified voices resume the thread for their room.

Reminders and routines remember the room where they were requested unless
another destination is specified. If that room's output is unavailable, the
delivery fails and the scheduler records the failure. Restart Cara after
changing room or device assignments.

Every hour from 7:00 to 22:00, Cara runs a silent heartbeat check. She works
through `HEARTBEAT.md`, where she notes what she promised to follow up on, and
looks at reminders, routines and background tasks that failed or were missed. The check never
speaks: what you should know is kept as a notice that she mentions the next
time you talk to her. Without checklist entries or failed runs, the check is
skipped without calling the model. Ask her to pause the checks, for example
until tomorrow morning, or set `heartbeat.schedule` in `cara.yml`.

### Nodes

A node is another device that lends Cara its microphone and speaker, such as a
Raspberry Pi in the office or a laptop in the living room. Cara herself keeps
running in one place; a node only captures and plays audio and stays connected
to her.

1. On the Cara host, give the node a name and a token under `nodes.tokens` in
   `cara.yml`, list its microphone under `audio.inputs` as `<name>: node` and
   its speaker under `audio.outputs` as `type: node`, and assign both to a
   room. The commented `nodes` example in [cara.yml](examples/cara.yml) shows
   all three. Create a token with
   `python -c "import secrets; print(secrets.token_urlsafe(32))"` and restart
   Cara.
2. On the node, install Cara the same way and start it with the Cara host's
   address:

   ```sh
   CARA_NODE_TOKEN=... uv run python -m cara.extensions.nodes ws://cara-host:8765 --name buero
   ```

   `--input-device` and `--output-device` take PortAudio device indices when
   the system defaults are not the right ones.

The node needs no API keys and no `cara.yml`. It cancels the echo of its own
speaker before the audio leaves, and Cara listens for the wake word on what
arrives. A node may connect after Cara started and reconnects after an outage.
While it is away its microphone hears nothing, and speech sent to its speaker
fails like any unavailable output.

The connection is not encrypted. Use it on your home network, or over a
private network such as Tailscale or WireGuard when a node is elsewhere.

### Optional

- **Hue lights** use `HUE_BRIDGE_IP` and `HUE_APP_KEY` from `uv run hueify setup`. Ask Cara which lit lamps should breathe with her voice, or copy [the example rules](examples/hue.yaml) to `~/.cara/hue.yaml`. For faster feedback, set the matching `HUE_CLIENT_KEY` and create a Hue Entertainment area containing exactly those lamps.
- For a silent conversation-end signal, use the [status light example](examples/hue-conversation-light.yaml) in `~/.cara/hue.yaml` and set its target to a dedicated lamp. It stays lit between turns and fades out when the wake word is required again.
- **Sunrise alarm**: install [huerise](https://github.com/mathisarends/huerise) with `go install github.com/mathisarends/huego@v0.3.0` and `go install github.com/mathisarends/huerise@latest`, pair it once with `huego setup`, and copy [the bundle](examples/bundles/sunrise) to `~/.cara/bundles/sunrise`. Ask Cara to enable the `sunrise` bundle; then she wakes you by fading in a Hue scene until your wake time.
- **Fitbit and Pixel Watch**: install [fitbitctl](https://github.com/mathisarends/fitbitctl) with `go install github.com/mathisarends/fitbitctl/cmd/fitbitctl@v0.1.0`, set up a [Google Health OAuth client](https://github.com/mathisarends/fitbitctl#configure-google-health), export `FITBITCTL_CLIENT_ID` and `FITBITCTL_CLIENT_SECRET` before starting Cara, and sign in once with `fitbitctl auth login --open`. Copy [the bundle](examples/bundles/fitbit) to `~/.cara/bundles/fitbit` and ask Cara to enable the `fitbit` bundle; then she answers how you slept, how many steps you took or how your resting pulse developed.
- **Sonos and Spotify**: install the `sonos` and `spogo` CLIs, put them on `PATH`, and run `spogo auth import` once.
- **Acknowledgements**: while Cara works on a request, she says she is on it. A quick model (`acknowledgements.model`) writes a sentence for each request, such as “I'll check the rain.”, which is synthesized with the answer. `acknowledgements: null` acknowledges only corrections.
- **Direct commands**: frequent requests such as “lauter”, “Musik aus”, “Licht aus” or “Wie spät ist es?” can skip the model, so they take effect at once and always the same way. `commands.language` in `cara.yml` turns them on and names the language you give them in. An utterance is a command only when it matches one of the command's phrases as a whole; everything else goes to the model, as does a command that fails. The phrases come from the pack for that language ([de](cara/extensions/phrase_commands/packs/de.yml), [en](cara/extensions/phrase_commands/packs/en.yml)), which explains their syntax. Add phrases of your own, or a pack for another language, in `~/.cara/commands.<language>.yml`: it has the same form and extends the shipped pack, where mappings merge and lists replace. Volume and music commands (pause, continue, previous track; skipping ahead stays with the model, which can start new music when the queue runs out) act on the room's `music_output` and otherwise on the output Cara speaks through; music control needs a Sonos output. Light commands, such as “Licht aus”, “heller” or “Licht auf 40 Prozent”, switch and dim the room's `hue_room` and need the `hue` extra and a room in `rooms`. A command says nothing unless its pack entry has a `reply`, never opens a follow-up turn, and is left to the model while you speak over a response. The thread keeps what you said and what was done.
- **Thread continuation**: Cara continues the latest thread until `threads.idle_hours` or `threads.day_starts_at` ends it. Each new conversation in it begins as a request of its own; earlier messages only serve as background where the user refers back to them.
- **Listening history**: Spotify keeps only your last 50 played tracks, so Cara fetches them every 20 minutes and archives them in `~/.cara/listening.sqlite3`. Register an app in the [Spotify developer dashboard](https://developer.spotify.com/dashboard) with the redirect URI `http://127.0.0.1:8888/callback`, set `SPOTIFY_CLIENT_ID`, `SPOTIFY_CLIENT_SECRET` and `SPOTIFY_REDIRECT_URI`, and sign in once with `uv run python -m cara.extensions.listening_history login`. Set `listening_history.spotify_poll_minutes` to `null` in `cara.yml` to turn it off. Then ask “Was lief gestern Abend?” or “Was höre ich abends am liebsten?”
- **Voice recordings**: to check how well Cara hears you and where the microphones work best, she can keep every turn in an S3-compatible store such as SeaweedFS or MinIO. Per turn she stores what the recognizer received, after echo cancellation, with its transcript, and what she said with its text: a WAV file and a JSON file each, under `<day>/<conversation>/<time>_<turn>_<user|assistant>`, and `<day>/<conversation>/conversation.wav` joins both sides of all turns to listen through. Start a store, for example SeaweedFS with `docker run -d -p 8333:8333 -p 8888:8888 -e AWS_ACCESS_KEY_ID=cara -e AWS_SECRET_ACCESS_KEY=<secret> -e S3_BUCKET=cara-recordings -v seaweed-data:/data chrislusf/seaweedfs`, set `voice_recordings.endpoint: localhost:8333` in `cara.yml`, and export the same keys as `RECORDINGS_S3_ACCESS_KEY` and `RECORDINGS_S3_SECRET_KEY`. With `voice_recordings.audio_url: http://localhost:8888/buckets/cara-recordings`, the audio links in traces open through SeaweedFS's filer without signed requests. The recordings contain everything said to Cara, so keep the store private.
- **Tracing**: to see which context Cara had in each turn, where time goes, and to collect cases for evals, she can trace every turn. A voice turn is the root of its trace: what the recognizer understood, who spoke, how long until the first audio, and with voice recordings on, links to the audio you spoke and the audio she answered with. Below it are recognition, speaker identification, opening the thread, synthesis and the agent turns, with each model call's full context (instructions, history, tool results) and answer, and each tool call with its arguments and result. Functions marked with harnessed's `@traced`, such as the web search and weather providers, add spans of their own. A recording's JSON file and its trace share the voice turn's ID. Secrets from environment variables named like `*KEY`, `*TOKEN`, `*SECRET` or `*PASSWORD` are redacted.
  - **Phoenix**: start [Arize Phoenix](https://arize.com/docs/phoenix), for example `docker run -d -p 6006:6006 -e PHOENIX_WORKING_DIR=/mnt/data -v phoenix-data:/mnt/data arizephoenix/phoenix:latest`, and set `tracing.endpoint: http://localhost:6006/v1/traces` in `cara.yml`. Traces appear in the project `tracing.project` (default `cara`); the Sessions view groups them by thread. Phoenix's REST API returns the same spans, for example `curl 'http://localhost:6006/v1/projects/cara/spans?span_kind=LLM&limit=20'`.
  - **Turn log**: with `tracing.turn_log: true`, Cara also writes each finished trace as one JSON line to `~/.cara/traces/turns-<date>.jsonl`, so an agent can find a turn without Phoenix, for example `jq 'select(.voice.transcript // "" | test("Hamburg"))' ~/.cara/traces/turns-*.jsonl`. A line has the `trace_id` (the same as in Phoenix), `voice` (`turn_id`, transcript, speaker, room, thread, `acknowledgement_outcome`, `acknowledgement`, `acknowledgement_ms`, `acknowledgement_verdict`, `acknowledgement_raw_text`, `command`, `command_result`, `first_text_ms`, `first_audio_ms`, `user_audio`, `spoken_text`, `speech_findings`, `assistant_audio`; null for background work) and `agent_turns`, each with `input`, `output`, `model_calls` (with `messages`, the complete context, and the model's `response`) and `tool_calls`. An agent turn that ends after its voice turn, such as one you interrupted and continued, follows in a line of its own with the same `trace_id`. [records.py](cara/extensions/tracing/records.py) describes the format. The files grow with every turn and are never pruned.
- **Speaker identification**: enroll each person once, then start Cara with the extra:

  ```sh
  uv run --extra speakers python -m cara.extensions.speakers enroll Anna
  uv run --extra speakers python -m cara
  ```

The wake word and voice are set in `cara.yml`; which plugins Cara runs, and where, is wired in [the host factories](cara/composition/hosts.py).

## Folder structure

```
cara/
├── agent/, composition/       agent and the wiring of all plugins
├── voice/                     voice loop: listening, turns, barge-in, playback
├── audio/, speech/            audio and speech contracts
├── llms/, threads/            model switching and conversation storage
└── extensions/                one folder per capability (wake word, memory, hue, sonos, camera, ...)
examples/                      cara.yml, hue.yaml, skills and bundles to copy into ~/.cara
tests/                         offline test suite
```

Cara keeps everything she knows in `~/.cara`:

```
~/.cara/
├── cara.yml                   settings
├── SOUL.md                    persona and speaking style
├── USER.md                    your profile and preferences
├── MEMORY.md                  durable facts and decisions
├── TOOLS.md                   which device belongs to which room
├── DREAMS.md                  log of the nightly memory changes
├── HEARTBEAT.md               what the hourly check follows up on
├── heartbeat.json             when the last check ran and whether checks are paused
├── hue.yaml                   lights that react to voice events
├── skills/                    one folder per skill
├── skill-review/              review positions and earlier skill versions
├── bundles/                   one folder per bundle, described by its bundle.yaml
├── bundles.yaml               which bundles are enabled
├── threads.sqlite3            conversations
├── listening.sqlite3          tracks you played on Spotify
├── traces/                    turn log, one JSON line per turn (optional)
└── automations.sqlite3        reminders, routines and notices from the checks
```

Cara can edit these files herself, so most changes work by asking her.
Following Hermes Agent, each kind of file has its own tool with its own rules:

- **Memory** (`USER.md`, `MEMORY.md`, `TOOLS.md`): the `memory` tool adds,
  patches or removes one-line entries marked `(said)` or `(inferred)`. Each
  file has a character budget, and entries that read like instructions to an
  assistant are refused. The prompt shows the files as they were when the
  conversation opened, so the cached prompt stays valid. The nightly dream
  uses the same tool, so it keeps the same rules.
- **Skills** (`skills/`): `skill_manage` creates, edits, patches and deletes
  skills and their files. It checks each SKILL.md and keeps every replaced or
  deleted file under `skill-review/versions/<skill>/`. `skills_list` shows the
  current skills; a new one loads from the next conversation on.
- **Other files**: `read_file`, `edit` and `write_file`. `write_file` replaces
  an existing file only after Cara read all of it, unchanged since.

The file tools refuse the memory files, `DREAMS.md` and `skills/`, so no change
bypasses those rules. The shell runs any program, as in Hermes Agent, so it is
no security boundary for them.

After two quiet minutes in a thread, Cara's selected model reviews the completed
user turns in the background. It sees a short transcript with tool calls and
results, can read more of the thread, and decides whether to edit an existing
workspace skill. Later turns can continue while the review runs. Replaced
instructions are kept under `~/.cara/skill-review/versions/<skill>/`.
Set `skill_review.idle_delay_seconds` in `cara.yml` to change the delay, or
set it to `null` to disable reviews. Tracking starts with turns recorded by
this version. Pending work resumes after a restart.

## Development

The tests and type checkers cover every integration, so install all extras:

```sh
uv sync --all-extras
uv run --python 3.14 pytest tests
```

`uv run` keeps the extras, while a later `uv sync` without `--all-extras`
removes them again.

### Decision models

Install the optional Jev provider with `uv sync --extra typesafe` and set
`TYPESAFE_API_KEY` in the environment. Each field of the output model receives
an answer to one named question, with the selected option, confidence, and
probabilities. The client evaluates the questions together in one request.

```python
from pydantic import BaseModel

from cara.llms import Choice, ChoiceAnswer, DecisionClient


class MessageDecision(BaseModel):
    intent: ChoiceAnswer


async def classify_message(text: str) -> MessageDecision:
    decision_client = DecisionClient.jev()
    intent = Choice(
        "What does the message ask for?",
        options={"information": "An answer to a question", "action": "A task to perform"},
    )
    return await decision_client.decide(
        state=text,
        output_type=MessageDecision,
        questions={"intent": intent},
    )
```

`DecisionClient.jev()` defaults to `jev-latest`. Pass a model name to select
another version. `TYPESAFE_BASE_URL` selects a compatible endpoint. To use
another Pydantic AI decision model, pass the model to `DecisionClient`.

### Text chat

To try Cara without a microphone, or to let an agent dogfood her, chat with her in the terminal:

```sh
uv run --env-file .env python -m cara chat
```

The chat runs the same model, tools, memory and acknowledgements as a voice turn, and shows what Cara would say, each tool call with its arguments and result, and the time until her first words. Its tools act on the real home, but it never touches `~/.cara`: on the first start it copies settings, persona, memory, skills and bundles into `~/.cara-chat` (`--home`), along with a snapshot of the listening history. Threads and automations start empty there, so a copied reminder never fires twice. `--reset` seeds the directory again.

- `-m TEXT` (repeatable) or piped lines script a conversation; Cara answers each in turn and the chat ends after them. `--wait SECONDS` keeps it open for reminders and background tasks that finish later. [examples/chat](examples/chat) holds conversations to compare after a prompt change, for example `uv run --env-file .env python -m cara chat < examples/chat/lookups.txt`.
- `--model` picks another model from `cara.yml`.
- `/new` starts a new thread, `/prompt` writes the complete latest model request to `~/.cara-chat/last-request.md`, `/quit` ends the chat.

Each turn is traced like a voice turn, into the Phoenix project `<tracing.project>-chat` and the turn log in `~/.cara-chat/traces/`. `spoken_text` holds what Cara would say and `speech_findings` what a listener would stumble over in it: Markdown, lists, code, cron expressions, paths, URLs, IDs, machine timestamps, emoji, letters of another script, or a reply longer than half a minute. `acknowledgement_outcome` tells what became of the short acknowledgement: `spoken` ahead of the answer, `silent` when its model chose to say nothing, `late` when the answer came first, or `failed`; the chat's summary line shows the same, with the sentence a late acknowledgement would have said. `acknowledgement_verdict` and `acknowledgement_raw_text` say why: what the acknowledgement model wrote, up to where Cara stopped reading, and whether its first part was `usable`, a `skip`, `too long`, or `stopped` early by the provider. Voice turns record all of this as well.

[examples/chat/acknowledgements.py](examples/chat/acknowledgements.py) scores the acknowledgement prompt on utterances that should and should not get one: `uv run --env-file .env python examples/chat/acknowledgements.py --samples 3`.

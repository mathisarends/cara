# Development

## Code layout

```
cara/
├── agent/, composition/       agent and the wiring of all plugins
├── voice/                     voice loop: listening, turns, barge-in, playback
├── audio/, speech/            audio and speech contracts
├── llms/, threads/            model switching and conversation storage
└── extensions/                one folder per capability (wake word, memory, hue, sonos, camera, ...)
docs/                          guides
examples/                      cara.yml, hue.yaml, skills and bundles to copy into ~/.cara
tests/                         offline test suite
```

Which plugins Cara runs, and where, is wired in [the host factories](../cara/composition/hosts.py). [AGENTS.md](../AGENTS.md) holds the code conventions.

## Plugin lifetimes

The application installs channel and device plugins once in a Harnessed `Scope`. Each conversation and isolated turn opens its own `Agent` session. Pass shared resources to the agent explicitly with `Service` or a plugin constructor. Keep their cleanup in the application scope so closing one conversation leaves the other sessions running.

Give every model-facing tool a description with `@tool(description="...")`. For choices that depend on the current configuration, describe the options in the instructions or a listing tool and report invalid values with `ToolError`.

## Tool search

Cara chooses which schemas can wait. [Harnessed 0.38](https://github.com/mathisarends/harnessed/blob/v0.38.0/docs/guides/tool-search.md) owns search, ranking, provider support and replay. The [conversation factory](../cara/composition/conversations.py) installs `ToolSearch` only when [explicitly enabled](setup.md#tool-search). Without it, Harnessed sends even tools marked `deferred=True` in full.

For a rarely used Python tool, including one in a bundle, use `@tool(deferred=True, description="...")`. Keep common voice actions direct. Harnessed matches words in names, descriptions and parameters with BM25. Give tools distinctive names and describe what they do. A search for `wake word` can find `list_wake_words` even when the user asked in German. A German query alone may miss English descriptions.

The model calls `search_tools` and can use the matching schemas on its next step. The original tool still runs under its own name with the usual checks. Search results in the conversation determine which schemas remain loaded. A compacted-away result may require a new search. Use `/prompt` in chat to see which schemas are still deferred. Compare input tokens, search steps and time to first audio on the same tasks before deciding whether search helps a home.

[Hermes](https://hermesagent.com/docs/user-guide/features/tool-search) and [OpenClaw](https://docs.openclaw.ai/tools/tool-search) also keep frequently needed tools direct. Both offer separate operations to find, describe and invoke other tools. Cara uses Harnessed’s existing tool calls and leaves activation to the user. On [OpenAI Responses](https://developers.openai.com/api/docs/guides/tools-tool-search), a deferred function can still expose its name and description. Counting functions or measuring request bytes alone cannot establish token savings.

## Code and schema descriptions

Use names, types and tests to explain behavior. Smelt rejects prose comments and module docstrings in `cara` and `tests`. Tests also forbid class and function docstrings. In `cara`, keep docstrings for interface contracts and descriptions that Pydantic includes in generated schemas. When changing a description, check the generated schema for the tool and any enums or nested types it uses.

## Audio streams

Each node shares one WebSocket with the hub. The [node protocol](../cara/extensions/nodes/protocol.py) uses JSON text frames for control and binary frames for audio. Each microphone frame starts with one byte of echo confidence (0 to 255), followed by 16 kHz mono PCM. In the other direction, `speaker.start` sets the sample rate and channel count for the raw PCM frames that follow. The hub sends `speaker.finish` after the last frame. The node replies with `speaker.finished` once playback ends.

[Sonos](../cara/extensions/sonos/speaker.py) cuts off a clip when its stream stops growing. While Cara waits for the answer after an acknowledgement, she adds silence to keep the clip playing. The amount of silence queued ahead of playback also limits how long the next words have to wait. Cara renews the volume reduction while listening so that the speaker restores playback even if Cara disconnects.

## Tests

The tests and type checkers cover every integration, so install all extras:

```sh
uv sync --all-extras
uv run --python 3.14 pytest tests
```

`uv run` keeps the extras, while a later `uv sync` without `--all-extras` removes them again.

## Text chat

To try Cara without a microphone, or to let an agent dogfood her, chat with her in the terminal:

```sh
uv run --env-file .env python -m cara chat
```

The chat runs the same model, tools, memory and acknowledgements as a voice turn, and shows what Cara would say, each tool call with its arguments and result, and the time until her first words. Its tools act on the real home, but it never touches `~/.cara`: on the first start it copies settings, persona, memory, skills and bundles into `~/.cara-chat` (`--home`), along with a snapshot of the listening history.

Threads and automations start empty there, so a copied reminder never fires twice. `--reset` seeds the directory again.

- `-m TEXT` (repeatable) or piped lines script a conversation; Cara answers each in turn and the chat ends after them. `--wait SECONDS` keeps it open for reminders and background tasks that finish later.

  [examples/chat](../examples/chat) holds conversations to compare after a prompt change, for example `uv run --env-file .env python -m cara chat < examples/chat/lookups.txt`.
- `--model` picks another model from `cara.yml`.
- `/new` starts a new thread, `/prompt` writes the complete latest model request to `~/.cara-chat/last-request.md`, `/quit` ends the chat.

Each turn is traced like a voice turn, into the Phoenix project `<tracing.project>-chat` and the turn log in `~/.cara-chat/traces/`. `spoken_text` holds what Cara would say and `speech_findings` what a listener would stumble over in it: Markdown, lists, code, cron expressions, paths, URLs, IDs, machine timestamps, emoji, letters of another script, or a reply longer than half a minute.

`acknowledgement_outcome` tells what became of the short acknowledgement: `spoken` ahead of the answer, `silent` when its model chose to say nothing, `late` when the answer came first, or `failed`; the chat's summary line shows the same, with the sentence a late acknowledgement would have said.

`acknowledgement_verdict` and `acknowledgement_raw_text` say why: what the acknowledgement model wrote, up to where Cara stopped reading, and whether it was `usable`, a `skip`, or `stopped` early by the provider. Voice turns record all of this as well.

[examples/chat/acknowledgements.py](../examples/chat/acknowledgements.py) scores the acknowledgement prompt on utterances that should and should not get one: `uv run --env-file .env python examples/chat/acknowledgements.py --samples 3`.

## Tracing

The [voice span](../cara/voice/tracing.py) is named `cara.voice_turn`. Its child agent turns use the [Harnessed and OpenInference names](../cara/extensions/tracing/attributes.py). Use `session.id` to find the conversation thread and `cara.voice.turn_id` to find the matching recording.

To see which context Cara had in each turn, where time goes, and to collect cases for evals, she can trace every turn. A voice turn is the root of its trace: what the recognizer understood, who spoke, how long until the first audio, and with voice recordings on, links to the audio you spoke and the audio she answered with.

Below it are recognition, speaker identification, opening the thread, synthesis and the agent turns, with each model call's full context (instructions, history, tool results) and answer, and each tool call with its arguments and result.

Functions marked with harnessed's `@traced`, such as the web search and weather providers, add spans of their own. A recording's JSON file and its trace share the voice turn's ID. Secrets from environment variables named like `*KEY`, `*TOKEN`, `*SECRET` or `*PASSWORD` are redacted.

- **Phoenix**: start [Arize Phoenix](https://arize.com/docs/phoenix), for example `docker run -d -p 6006:6006 -e PHOENIX_WORKING_DIR=/mnt/data -v phoenix-data:/mnt/data arizephoenix/phoenix:latest`, and set `tracing.endpoint: http://localhost:6006/v1/traces` in `cara.yml`. Traces appear in the project `tracing.project` (default `cara`); the Sessions view groups them by thread. Phoenix's REST API returns the same spans, for example `curl 'http://localhost:6006/v1/projects/cara/spans?span_kind=LLM&limit=20'`.
- **Turn log**: with `tracing.turn_log: true`, Cara also writes each finished trace as one JSON line to `~/.cara/traces/turns-<date>.jsonl`, so an agent can find a turn without Phoenix, for example `jq 'select(.voice.transcript // "" | test("Hamburg"))' ~/.cara/traces/turns-*.jsonl`.

  A line has the `trace_id` (the same as in Phoenix), `voice` (`turn_id`, transcript, speaker, room, thread, `acknowledgement_outcome`, `acknowledgement`, `acknowledgement_ms`, `acknowledgement_verdict`, `acknowledgement_raw_text`, `first_text_ms`, `first_audio_ms`, `user_audio`, `spoken_text`, `speech_findings`, `assistant_audio`; null for background work) and `agent_turns`, each with `input`, `output`, `model_calls` (with `messages`, the complete context, and the model's `response`) and `tool_calls`.

  An agent turn that ends after its voice turn, such as one you interrupted and continued, follows in a line of its own with the same `trace_id`. [records.py](../cara/extensions/tracing/records.py) describes the format. The files grow with every turn and are never pruned.

## Voice command plugins

For a new phrase or a shortcut to a particular device, [edit the YAML rules](setup.md#direct-voice-commands). The settings loader merges named overrides with the [bundled rules](../cara/settings/fast_path.yml) and validates them before they reach the voice loop. Each turn takes a snapshot of the active rules. A reload cannot change the actions for a transcript already in progress.

For a new device capability, define a `CommandRule` subclass in the extension with a literal `action` and any additional parameters. Export it without importing the device library. Register its schema in [fast_path.py](../cara/settings/fast_path.py) and install the provider in the composition root. In the provider, select your rule type from `event.rules` and call `rule.templates(event.room_id, target_room_id)` to respect room targeting. Bind only supported operations to known devices.

A host plugin can handle `CollectCommands` to add phrases and a bound `VoiceCommand` to the turn's catalog. Read device names in the background. Collection and matching must have no side effects, since a tentative transcript can change. Each action must target a particular device. Duplicate phrases from different commands are ambiguous and fall through to the conversation. The optional local recognizer and the final transcript matcher use the same catalog.

Use `catalog.add(..., keyterm=...)` to give the recognizer a short name from the current room. Use `catalog.add_variant(...)` only for narrowly defined variants of a complete request. Exact phrases take precedence, including collisions, and the catalog rejects competing variant matches.

The voice trace and turn log include `command`, `command_failed` and `command_ms` for direct actions. The timer starts at the final transcript and ends when the device call returns or fails. The voice loop never retries a failed write through the agent, since the device might already have applied it.

## Decision models

Install the optional Jev provider with `uv sync --extra typesafe` and set `TYPESAFE_API_KEY` in the environment. Each field of the output model receives an answer to one named question, with the selected option, confidence, and probabilities. The client evaluates the questions together in one request.

```python
from pydantic import BaseModel

from cara.llms import Choice, ChoiceAnswer, DecisionClient


class MessageDecision(BaseModel):
    intent: ChoiceAnswer


async def classify_message(text: str) -> MessageDecision:
    decision_client = DecisionClient.jev()
    intent = Choice(
        "What does the message ask for?",
        options={
            "information": "An answer to a question",
            "action": "A task to perform",
        },
    )
    return await decision_client.decide(
        state=text,
        output_type=MessageDecision,
        questions={"intent": intent},
    )
```

`DecisionClient.jev()` defaults to `jev-latest`. Pass a model name to select another version. `TYPESAFE_BASE_URL` selects a compatible endpoint. To use another Pydantic AI decision model, pass the model to `DecisionClient`.

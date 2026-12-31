# Development

## Code layout

```
cara/
  composition/             voice host, device routing and plugin selection
  integrations/            public contracts for application integrations
  runtime/, timeline/      worker supervision, session tools and local history
  settings/                configuration and live reload
  agent/                   conversations and agent hooks
  voice/                   how others start, interrupt and extend a voice conversation
    loop/                  microphone, turns and playback, independent of the engine
    backend/               contract between the loop and a voice engine
    openai_live/           the voice engine, GPT-Live
    lifecycle/             events that lights, tones and logs react to
    wake_word/, barge_in/, earcons/   plugins that extend the loop
    speech_detection/      whether a microphone frame contains speech
    wording/               reply language and rules for spoken text
  audio/                   local and Sonos audio, echo cancellation
  devices/, home/          cameras and nodes, Hue and presence
  situation/, conversations/  rooms, time, recent dialogue and history
  workspace/               memory, skills, bundles and file protection
  automations/, tasks/     schedules, alarms, heartbeat and background work
  weather/, websearch/     weather and web search
  llms/, tracing/          models and observability
integrations/              Huerise, Spotify and other application integrations
tests/                     offline tests grouped by domain
docs/, examples/           guides and sample configuration
```

Keep each integration with its domain. Import a package through its facade. [GPT-Live](../cara/voice/openai_live/turns.py) implements [VoiceBackend](../cara/voice/backend/port.py) and publishes events and audio through [BackendStreams](../cara/voice/backend/streams.py). The loop knows only this contract, so its tests run without a network. Plugins outside the loop use the hooks and activations that `cara.voice` exports.

[The voice host](../cara/composition/hosts.py) sets up the workspace, devices, automations and conversations. [Home](../cara/composition/home.py) connects microphones, GPT-Live, presence and workspace maintenance. [AGENTS.md](../AGENTS.md) covers the coding conventions.

## Plugin lifetimes

The application installs channel and device plugins once in a Harnessed `Scope`. Each conversation and isolated turn opens its own `Agent` session. Pass shared resources to the agent explicitly with `Service` or a plugin constructor. Keep their cleanup in the application scope so closing one conversation leaves the other sessions running.

Give every model-facing tool a description with `@tool(description="...")`. For choices that depend on the current configuration, describe the options in the instructions or a listing tool and report invalid values with `ToolError`.

## Code and schema descriptions

Use names, types and tests to explain behavior. Smelt rejects prose comments and module docstrings in `cara` and `tests`. Tests also forbid class and function docstrings. In `cara`, keep docstrings for interface contracts and descriptions that Pydantic includes in generated schemas. When changing a description, check the generated schema for the tool and any enums or nested types it uses.

## Optional integrations

For applications that contribute background work or session tools, see the [integration contract](integrations.md#adding-an-integration). The composition root selects the providers at startup.

An integration that only some homes have, such as Hue or the camera, brings its libraries through an extra in `pyproject.toml`, listed in `cara.extras.Extra`.

- `cara.settings` must load without any extra. Keep the package facade importable too. Load library-bound exports on first access through `__getattr__` or import the library when the plugin starts using it.
- In the composition root, use `installed(Extra.X)` for automatic integrations and `require_extra(Extra.X, feature)` for ones enabled in `cara.yml`. Import a lazily exported class inside the function that builds it.
- A new extra needs an entry under `architecture.optional_imports.extras` and one under `architecture.third_party` in `smelt.yml`, so Smelt keeps its library out of startup and inside the package that integrates it.

## Audio and video streams

Each node shares one WebSocket with the hub. The [node protocol](../cara/devices/nodes/protocol.py) uses JSON text frames for control and binary frames for audio. After `hello`, the node names the hardware behind its audio in `devices.in_use` and repeats it on every change. Each microphone frame starts with one byte of echo confidence (0 to 255), followed by 16 kHz mono PCM.

In the other direction, `speaker.start` sets the sample rate and channel count for the raw PCM frames that follow. The hub sends `speaker.finish` after the last frame. The node replies with `speaker.finished` once playback ends.

[Sonos](../cara/audio/sonos/speaker.py) can fetch a clip well before playback starts. Cara uses Sonosify's first `ACTIVE` timestamp to track speech progress and guide echo cancellation. If the report times out, the HTTP request time provides an estimate. The echo canceller checks the microphone signal near the expected position and searches the full reference if needed.

Sonos cuts off a clip when its stream stops growing. Cara fills gaps with silence and includes that silence in the echo reference so the next words stay aligned. She renews the volume reduction while listening so that the speaker restores playback even if Cara disconnects.

Camera nodes advertise names and descriptions in `hello`. A `camera.start` requests one base64 JPEG in a JSON `camera.frame`. Each `camera.next` requests another. Stream IDs separate concurrent views during a switch. Nodes release the camera on stop, disconnect or five seconds after sending a frame without a new request.

## Tests

The tests and type checkers cover every integration, so install all extras:

```sh
uv sync --all-extras
uv run --python 3.14 pytest tests
```

`uv run` keeps the extras, while a later `uv sync` without `--all-extras` removes them again.

## Tracing

GPT-Live delegates work to the agent. Each delegation has its own trace. Use `session.id` to group traces from one conversation. Agent turns use the [Harnessed and OpenInference names](../cara/tracing/attributes.py).

Each agent turn includes the context sent to the model, its answer, and each tool call with its arguments and result.

`prefix_change` on a model call names the first reason why the request did not extend the previous one, such as `tools` or `messages`. The provider's prompt cache misses from there on. It is empty when the request only grew at the end.

Functions marked with harnessed's `@traced`, such as the web search and weather providers, add spans of their own. Secrets from environment variables named like `*KEY`, `*TOKEN`, `*SECRET` or `*PASSWORD` are redacted.

- **Phoenix**: start [Arize Phoenix](https://arize.com/docs/phoenix), for example `docker run -d -p 6006:6006 -e PHOENIX_WORKING_DIR=/mnt/data -v phoenix-data:/mnt/data arizephoenix/phoenix:latest`, and set `tracing.endpoint: http://localhost:6006/v1/traces` in `cara.yml`. Traces appear in the project `tracing.project` (default `cara`); the Sessions view groups them by session. Phoenix's REST API returns the same spans, for example `curl 'http://localhost:6006/v1/projects/cara/spans?span_kind=LLM&limit=20'`.
- **Turn log**: with `tracing.turn_log: true`, Cara also writes each finished trace as one JSON line to `~/.cara/traces/turns-<date>.jsonl`, so an agent can find a turn without Phoenix, for example `jq 'select(any(.agent_turns[]; .input | tostring | test("Hamburg")))' ~/.cara/traces/turns-*.jsonl`.

  Each line contains a `trace_id` matching Phoenix and an `agent_turns` list. Each turn includes `session_id`, `input`, `output`, `model_calls` and `tool_calls`.

  An agent turn that outlives the root of its trace follows in a line of its own with the same `trace_id`. [records.py](../cara/tracing/records.py) describes the format. The files grow with every turn and are never pruned.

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

# Cara

Cara runs a Harnessed agent with a configurable model, tools and interaction plugins. The default voice profile listens for ?Hey Mycroft?, streams a confirmed utterance from Deepgram Flux to the model and speaks the response using Deepgram Aura. The text profile runs the same model and tools in a terminal.

## Run

Set `OPENAI_API_KEY` in the launch environment for the default OpenAI model. Voice also requires `DEEPGRAM_API_KEY`, a microphone and a playback device. From the repository root, choose a profile.

```sh
uv run --python 3.14 cara
uv run --python 3.14 cara --interface text
```

Speak during a response to interrupt it. The follow-up listening window opens when playback finishes. In the terminal, enter `/exit` to quit.

## Configuration

Cara reads `cara.yml` in the launch directory. Use `--config PATH` to select another file. Existing `voice.yml` and `voice.yaml` files are also discovered. When migrating from Hermes, replace the `hermes` command and working directory section with a `model` value and remove obsolete `room`, `session.channel`, Hue and Sonos audio-focus settings. The standard installation includes the Harnessed OpenAI provider.

```yaml
model: openai:gpt-4.1-mini
interface: voice
deepgram:
  stt_model: flux-general-multi
  tts_model: aura-2-viktoria-de
activation:
  wake_word:
    word: hey_mycroft
barge_in:
  type: speech
session:
  speech_start_timeout: 8
```

Set `barge_in.type` to `speech`, `wake_word` or `disabled`. The speech-start timeout stops counting once speech begins. The voice profile supports local and Sonos playback, echo cancellation and optional earcons through `integrations.sounds.enabled`.

## Compose an agent

`CaraAgent` takes a Harnessed model object or provider string and a list of plugins. Pass a Harnessed `Plugin` with a `@tool` method to give either profile a model-callable tool.

Both CLI profiles include the `WebSearch` plugin. To include web search in a custom agent, add `WebSearch()` to its plugin list as shown below. The tool returns titles, URLs and snippets from Exa, Parallel, Firecrawl or Keenable. It rotates across these providers without API keys. If a provider becomes unavailable, the search continues with the next provider. After 60 seconds the affected provider can serve one recovery probe.

Both profiles also include three independently mountable plugins:

- `Weather` returns current conditions and a three-day forecast for coordinates, with daily highs and lows in °C. It tries [Open-Meteo](https://open-meteo.com/) first, then [wttr.in](https://wttr.in/) if the first provider is unavailable. Both use the same circuit breaker as web search.
- `Location` looks up the Cara host's position on demand. On Windows it uses the system location permission and returns the position source, accuracy in metres and fix time. For a stationary device on any platform, set `CARA_DEVICE_COORDINATES` in the launch environment to `latitude,longitude`. This takes precedence over the system sensor. To look up the town, district and postcode, Cara sends coordinates rounded to three decimal places to [Photon](https://photon.komoot.io/) using [OpenStreetMap data](https://www.openstreetmap.org/copyright). If that lookup fails, the coordinates are still available.
- `Clock` returns the current date, weekday, time, UTC offset and timezone. It uses the host's timezone by default and also accepts an IANA timezone such as `Europe/Berlin`.

For a question like “Wann schließt der MediaMarkt heute?”, Cara can combine the locality and local date with web search to check the relevant branch's published hours. If the device cannot provide its location, Cara can ask for the town or postcode. Custom agents select these tools through their plugin list.

```python
import asyncio

from cara import CaraAgent
from cara.plugins.text import Terminal
from cara.plugins.web_search import WebSearch

terminal = Terminal()
web_search = WebSearch()
agent = CaraAgent("openai:gpt-4.1-mini", plugins=[terminal, web_search])
asyncio.run(agent.run())
```

Harnessed SDK `Plugin` recipes mount per conversation. They expose model tools and model hooks. With Harnessed 0.30, a plugin can bring skills through `skills()` and MCP connections through `mcp_servers()`. Each follows the plugin's activation. Cara installs both Harnessed extras, so plugins passed to `CaraAgent` can use `Skill.from_dir(...)` for on-disk skills and `MCP.http(...)` or `MCP.stdio(...)` for MCP servers. See the [Harnessed skills guide](https://github.com/mathisarends/harnessed/blob/v0.30.0/docs/guides/skills.md) and the [MCP guide](https://github.com/mathisarends/harnessed/blob/v0.30.0/docs/guides/mcp.md).

Pass `harnessed.experimental.Extensions(directory)` as a plugin to let the model load, replace and unload Python plugins in the running conversation. Their instructions join the system prompt while mounted. Extensions execute in Cara's process with its privileges. See the [Harnessed extensions guide](https://github.com/mathisarends/harnessed/blob/v0.30.0/docs/guides/extensions.md).

Harnessed kernel `PluginBase` recipes mount for the lifetime of the local application. They own devices, recognition and synthesis connections, wake word detection and interruption policies. The voice profile composes these recipes in [profiles.py](src/cara/profiles.py). The distinction lets Cara discard an inactive conversation while keeping its devices available for the next wake word.

The voice control loop serializes changes of speaker. At barge-in it stops playback, cancels and drains the current model run, records that playback may be incomplete and listens again from the triggering microphone frame. Completed tool results remain in the conversation. Text deltas feed phrase buffering and synthesis. Tool activity travels through typed lifecycle hooks, and reasoning and tool payloads stay out of playback.

## Development

Run the offline suite with `uv run --python 3.14 pytest tests`. It exercises the voice profile with simulated devices and providers, including the embedded agent loop with a real tool plugin.

The [product vision](vision.md) describes Cara?s longer-term goals. The [standalone Hermes ACP example](examples/hermes_acp_chat.py) can still be run independently. The implementation before the rewrite is archived at the tag `archive/pre-rewrite-2026-10-30`.

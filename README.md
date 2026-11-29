# Cara

Cara runs a Harnessed agent with a configurable model, tools and interaction plugins. In voice mode Cara listens for “Hey Mycroft”, streams a confirmed utterance from Deepgram Flux to the model and speaks the response using Deepgram Aura. Text mode runs the same model and tools in a terminal.

## Run

Set `OPENAI_API_KEY` in the launch environment for the default OpenAI model. Voice also requires `DEEPGRAM_API_KEY`, a microphone and a playback device. Run either module from the repository root.

```sh
uv run python -m cara
uv run python -m cara.terminal
```

Speak during a response to interrupt it. The follow-up listening window opens when playback finishes. In the terminal, enter `/exit` to quit.

## Configuration

Set the model, plugins and their options in [composition.py](src/cara/composition.py). Move any settings from an existing YAML profile to the corresponding constructor there. The default voice composition uses local audio devices, echo cancellation, and `InterruptOnSpeech`.

- Set the wake word in `WakeWordSettings` and the speech-start timeout in `SpokenConversation`. The timeout stops counting once speech begins.
- Use `InterruptOnWakeWord()` in place of `InterruptOnSpeech` to interrupt with the wake word. Remove the interruption plugin to disable barge-in.
- Use `SonosDevices(settings)` in place of the local devices plugin to play through Sonos. Create `settings` with `SonosSettings(ip_address="…")` and import both from `cara.sonos`.
- Add `Earcons()` from `cara.earcons` to play sounds for voice events. Echo cancellation is enabled by including `EchoCancellation` in the voice plugins.

## Compose an agent

`CaraAgent` takes a Harnessed model object or provider string and a list of plugins. Pass a Harnessed `Plugin` with a `@tool` method to give either profile a model-callable tool.

Both modes include the `WebSearch` plugin. To include web search in a custom agent, add `WebSearch()` to its plugin list as shown below. The tool returns titles, URLs and snippets from Exa, Parallel, Firecrawl or Keenable. It rotates across these providers without API keys. If a provider becomes unavailable, the search continues with the next provider. After 60 seconds the affected provider can serve one recovery probe.

Both modes also include weather, local time and persistent memory.

- `Weather` returns current conditions and a three-day forecast for coordinates, with daily highs and lows in °C. It tries [Open-Meteo](https://open-meteo.com/) first, then [wttr.in](https://wttr.in/) if the first provider is unavailable. Both use the same circuit breaker as web search.
- Cara uses the Harnessed filesystem as memory in `~/.cara/memory/`, shared by the voice and text profiles. When a local question first needs the device's location, Cara asks for the town or postcode and writes the answer to `location.txt`. Later conversations read it from there. Tell Cara when the device moves to update the note. For weather, Cara can look up the coordinates of the named town or postcode using Open-Meteo geocoding.
- `Clock` returns the current date, weekday, time, UTC offset and timezone. It uses the host's timezone by default and also accepts an IANA timezone such as `Europe/Berlin`.

For a question like “Wann schließt der MediaMarkt heute?”, Cara can combine the locality and local date with web search to check the relevant branch's published hours. Custom agents select these tools through their plugin list.

```python
import asyncio

from cara import CaraAgent
from cara.terminal import Terminal
from cara.web_search import WebSearch

terminal = Terminal()
web_search = WebSearch()
agent = CaraAgent("openai:gpt-4.1-mini", plugins=[terminal, web_search])
asyncio.run(agent.run())
```

Harnessed SDK `Plugin` recipes mount per conversation. They expose model tools and model hooks. With Harnessed 0.30, a plugin can bring skills through `skills()` and MCP connections through `mcp_servers()`. Each follows the plugin's activation. Cara installs both Harnessed extras, so plugins passed to `CaraAgent` can use `Skill.from_dir(...)` for on-disk skills and `MCP.http(...)` or `MCP.stdio(...)` for MCP servers. See the [Harnessed skills guide](https://github.com/mathisarends/harnessed/blob/v0.30.0/docs/guides/skills.md) and the [MCP guide](https://github.com/mathisarends/harnessed/blob/v0.30.0/docs/guides/mcp.md).

Pass `harnessed.experimental.Extensions(directory)` as a plugin to let the model load, replace and unload Python plugins in the running conversation. Their instructions join the system prompt while mounted. Extensions execute in Cara's process with its privileges. See the [Harnessed extensions guide](https://github.com/mathisarends/harnessed/blob/v0.30.0/docs/guides/extensions.md).

Harnessed kernel `PluginBase` recipes mount for the lifetime of the local application. They own devices, recognition and synthesis connections, wake word detection and interruption policies. Each capability keeps its plugin entry point beside its implementation, such as the listener and activation source in [wake_word/](src/cara/wake_word/). Cara can discard an inactive conversation while keeping its devices available for the next wake word.

The voice control loop serializes changes of speaker. At barge-in it stops playback, cancels and drains the current model run, records that playback may be incomplete and listens again from the triggering microphone frame. Completed tool results remain in the conversation. Text deltas feed phrase buffering and synthesis. Tool activity travels through typed lifecycle hooks, and reasoning and tool payloads stay out of playback.

## Development

Run the offline suite with `uv run --python 3.14 pytest tests`. It exercises the voice profile with simulated devices and providers, including the embedded agent loop with a real tool plugin.

The [product vision](vision.md) describes Cara?s longer-term goals. The [standalone Hermes ACP example](examples/hermes_acp_chat.py) can still be run independently. The implementation before the rewrite is archived at the tag `archive/pre-rewrite-2026-10-30`.

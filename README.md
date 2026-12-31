# Cara

Cara is a voice assistant for your home. Say “Hey Jarvis”, ask something, and she answers out loud. She runs on your own computer and keeps talking with you while longer jobs run.

## What you can say

| You say                                                       | Cara                                          |
| ------------------------------------------------------------- | --------------------------------------------- |
| “What's the weather tomorrow?”                                | looks it up and answers                       |
| “Licht aus.” · “Szene Lesen.” · “Lauter.”                     | controls Hue or Sonos                         |
| “Play some jazz in the living room.”                          | starts music on the speaker in that room      |
| “Lass das Licht im Takt der Musik pulsieren.”                 | starts [Hue music sync](docs/hue.md) |
| “Remind me about the laundry at 6 pm.”                        | sets a reminder that survives a restart       |
| “Research which heat pump would suit our house.”              | researches in the background and reports back |
| “Look, what am I holding?”                                    | turns on the camera of that room and answers  |

## What she can do

- **Conversation**: interrupt her, follow up without the wake word or change a request while she works. She speaks English and German.
- **Home**: Philips Hue, Sonos and Spotify. Every room can have its own microphone and speaker.
- **Memory**: read and correct what she knows in Markdown files. She tidies them every night.
- **Background work**: [Codex](https://developers.openai.com/codex) handles research and changes to your repositories.
- **Routines**: schedule recurring tasks. A silent hourly check covers what she promised to watch.
- **Skills**: she writes her own, switches models and turns on bundles with new tools.

## Getting started

You need [uv](https://docs.astral.sh/uv/), Python 3.14, a microphone, a speaker and an OpenAI API key. [GPT-Live](docs/setup.md#gpt-live) holds the conversation; the model that does the work can also run on a Codex subscription. Shape her personality in [SOUL.md](docs/workspace.md#personality).

```sh
export OPENAI_API_KEY=...

mkdir -p ~/.cara/skills
cp examples/cara.yml ~/.cara/cara.yml
cp -r examples/skills/. ~/.cara/skills/

uv sync --extra hue --extra sonos    # the integrations your home has, or none
uv run python -m cara
```

Every setting is optional and explained in [cara.yml](examples/cara.yml). Most changes work by simply asking Cara.

## Integrations

[Huerise alarms and Spotify history](docs/integrations.md) are opt-in. Huerise needs no extra.

| Extra        | Adds                                                          |
| ------------ | ------------------------------------------------------------- |
| `hue`        | Hue lights, including lights that follow her voice            |
| `presence`   | [room activity and possible speaker movements](docs/setup.md#room-activity) from Zigbee2MQTT |
| `sonos`      | Sonos speakers for her voice and your music                   |
| `spotify`    | listening history for the authorized Spotify account          |
| `camera`     | live video and recordings                                     |
| `tracing`    | traces of every turn for debugging                            |

## Learn more

- [Setup](docs/setup.md): voice and wake word, rooms, extra devices and integrations
- [Cara's workspace](docs/workspace.md): what she keeps in `~/.cara` and how she edits it
- [Development](docs/development.md): tests, tracing and decision models

Cara is built on [Harnessed](https://github.com/mathisarends/harnessed), so the model, tools and devices are plugins you can swap or extend.

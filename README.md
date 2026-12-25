# Cara

Cara is a voice assistant for your home. Say “Hey Jarvis”, ask something, and she answers out loud. She runs on your own computer, switches your lights and music, remembers what matters to you, and keeps working on longer jobs while you go on talking to her.

## What you can say

| You say                                                       | Cara                                          |
| ------------------------------------------------------------- | --------------------------------------------- |
| “What's the weather tomorrow?”                                | looks it up and answers                       |
| “Licht aus.” · “Szene Lesen.” · “Lauter.”                     | controls Hue or Sonos directly                |
| “Play some jazz in the living room.”                          | starts music on the speaker in that room      |
| “Lass das Licht im Takt der Musik pulsieren.”                 | starts [Hue music sync](docs/hue.md) |
| “Remind me about the laundry at 6 pm.”                        | sets a reminder that survives a restart       |
| “Research which heat pump would suit our house.”              | researches in the background and reports back |
| “What did I listen to last night?”                            | searches your Spotify history                 |
| “What do you see?”                                            | takes a photo and describes it                |
| “Remember that I don't like cilantro.”                        | remembers it from now on                      |

Add your own [Hue and Sonos shortcuts](docs/setup.md#direct-voice-commands) under `fast_path.rules` in `~/.cara/cara.yml`. Cara picks up new phrases while she runs.

## What she can do

- **Talk like a person**: interrupt her, ask a follow-up without the wake word, or change a request while she works on it (“Direct connections only.”).
- **Run your home**: Philips Hue, Sonos and Spotify. Lights can breathe with her voice, and every room can have its own microphone and speaker.
- **Remember**: what she knows about you lives in plain Markdown files that you can read and correct. Every night she tidies them up.
- **Work in the background**: longer research or a change to one of your code repositories goes to [Codex](https://developers.openai.com/codex). She stays available meanwhile and tells you when it is done.
- **Follow through**: reminders, recurring routines and a silent hourly check of what she promised to keep an eye on.
- **See and recognize**: photos and short recordings through a camera, and who in the household is speaking.
- **Grow**: she writes and improves her own skills, switches between models, and turns on bundles with new tools.
- **Speak your language**: she listens and answers in English or German.

## Getting started

You need [uv](https://docs.astral.sh/uv/), Python 3.14, a microphone, a speaker, a [Deepgram](https://deepgram.com/) API key, and an OpenAI API key or a Codex subscription.

```sh
export DEEPGRAM_API_KEY=...
export OPENAI_API_KEY=...            # or run `codex login` and pick a codex- model

mkdir -p ~/.cara/skills
cp examples/cara.yml ~/.cara/cara.yml
cp -r examples/skills/. ~/.cara/skills/

uv sync --extra hue --extra sonos    # the integrations your home has, or --all-extras
uv run python -m cara
```

Every setting is optional and explained in [cara.yml](examples/cara.yml). Most changes work by simply asking Cara.

## Integrations

Each integration is an extra, so you only install what your home has.

| Extra        | Adds                                                          |
| ------------ | ------------------------------------------------------------- |
| `hue`        | Hue lights, including lights that follow her voice            |
| `local-commands` | [local German command recognition](docs/setup.md#direct-voice-commands) |
| `presence`   | [room activity and possible speaker movements](docs/setup.md#room-activity) from Zigbee2MQTT |
| `sonos`      | Sonos speakers for her voice and your music                   |
| `spotify`    | your Spotify listening history                                |
| `camera`     | photos and recordings                                         |
| `speakers`   | recognizing who is speaking                                   |
| `recordings` | recordings of every conversation, to check how well she hears |
| `tracing`    | a look inside every turn, for debugging                       |

## Learn more

- [Setup](docs/setup.md): voice and wake word, rooms, extra devices and integrations
- [Cara's workspace](docs/workspace.md): what she keeps in `~/.cara` and how she edits it
- [Development](docs/development.md): tests, text chat, tracing and decision models

Cara is built on [Harnessed](https://github.com/mathisarends/harnessed), so the model, tools and devices are plugins you can swap or extend.

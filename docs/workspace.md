# Cara's workspace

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
├── heartbeat.json             last check and pause status
├── hue.yaml                   lights that react to voice events
├── skills/                    one folder per skill
├── skill-review/              review positions and earlier skill versions
├── bundles/                   one folder and bundle.yaml per bundle
├── bundles.yaml               which bundles are enabled
├── conversations.sqlite3      conversations
├── timeline.sqlite3           optional integration events and sync cursors
├── traces/                    turn log, one JSON line per turn (optional)
└── automations.sqlite3        reminders, routines and notices from the checks
```

## Personality

Edit `~/.cara/SOUL.md` or ask Cara to change it. GPT-Live and the backend use the same text throughout a call. The next call picks up edits without a restart. Missing or blank files use Cara's default manner. Live also receives the call's start time, microphone room when known and available tool descriptions. Profile, memory and device notes stay with the backend, which can return relevant facts.

Keep the file short. Describe [how Cara should sound and react](https://developers.openai.com/api/docs/guides/live-prompting#personality) in everyday situations.

```markdown
You are Cara, my personal assistant. Speak calmly, with crisp diction.
Give me the outcome first. If a plan looks unwise, say why in one sentence.
Use dry understatement when I joke. When something fails, drop the humour
and tell me what still works.
```

Cara supplies the listening, interruption and delegation rules. Keep detailed tool procedures in skills.

## How Cara edits it

Cara can edit these files herself, so most changes work by asking her. Following Hermes Agent, each kind of file has its own tool with its own rules:

- **Memory** (`USER.md`, `MEMORY.md`, `TOOLS.md`): the `memory` tool adds, patches or removes one-line entries marked `(said)` or `(inferred)`. Each file has a character budget, and entries that read like instructions to an assistant are refused. The prompt shows the files as they were when the conversation opened, so the cached prompt stays valid. The nightly dream uses the same tool, so it keeps the same rules.
- **Skills** (`skills/`): `skill_manage` creates, edits, patches and deletes skills and their files. It checks each SKILL.md and keeps every replaced or deleted file under `skill-review/versions/<skill>/`. `skills_list` shows the current skills; a new one loads from the next conversation on. When a loaded skill changes, its new text joins the end of the conversation, so the cached prompt stays valid.
- **Other files**: `read_file`, `edit` and `write_file`. `write_file` replaces an existing file only after Cara read all of it, unchanged since.

The file tools refuse the memory files, `DREAMS.md` and `skills/`, so no change bypasses those rules. The shell runs any program, as in Hermes Agent, so it is no security boundary for them.

## Bundles and tool output

Each MCP server in a bundle's `bundle.yaml` can opt into two features. Set `skills: true` only if the server supports MCP skills. Otherwise the bundle cannot start. Set `server_instructions: true` to include a trusted server's instructions in Cara's prompt. Both options default to false and work for local and HTTP servers.

Cara can check why a tool is unavailable with `explain_tool` and inspect the active plugins and services without running the tool. Long tool results include a preview and a path for reading more with `read_tool_output`. A preview alone never authorizes replacing a file.

## Conversation history

Cara stores conversations in `conversations.sqlite3`. Older room histories remain searchable. Both models receive recent user exchanges, including direct voice replies. Reminders and announcements alone never extend the window.

After a restart Cara waits for a new request. Only recent dialogue carries over. Check the result of an interrupted action before asking her to repeat it.

Only human input goes into the index of your messages. Prompts from timers, routines and background work remain available to the model. The skill reviewer reads completed user turns and their tool results.

## Nightly dream

Each night after `dreaming.dreams_at`, Cara reads what you said in the day's conversations and adds lasting facts to `USER.md` and `MEMORY.md`. `DREAMS.md` lists every change with the messages behind it.

## Skill review

After two quiet minutes in a conversation, Cara's selected model reviews the completed user turns in the background. It sees a short transcript with tool calls and results, can read more of the conversation, and decides whether to edit an existing workspace skill. Later turns can continue while the review runs.

Replaced instructions are kept under `~/.cara/skill-review/versions/<skill>/`. Set `skill_review.idle_delay_seconds` in `cara.yml` to change the delay, or set it to `null` to disable reviews. Tracking starts with turns recorded by this version. Pending work resumes after a restart.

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
├── heartbeat.json             when the last check ran and whether checks are paused
├── hue.yaml                   lights that react to voice events
├── skills/                    one folder per skill
├── skill-review/              review positions and earlier skill versions
├── bundles/                   one folder per bundle, described by its bundle.yaml
├── bundles.yaml               which bundles are enabled
├── conversations.sqlite3      conversations
├── listening.sqlite3          tracks you played on Spotify
├── traces/                    turn log, one JSON line per turn (optional)
└── automations.sqlite3        reminders, routines and notices from the checks
```

## How Cara edits it

Cara can edit these files herself, so most changes work by asking her. Following Hermes Agent, each kind of file has its own tool with its own rules:

- **Memory** (`USER.md`, `MEMORY.md`, `TOOLS.md`): the `memory` tool adds, patches or removes one-line entries marked `(said)` or `(inferred)`. Each file has a character budget, and entries that read like instructions to an assistant are refused. The prompt shows the files as they were when the conversation opened, so the cached prompt stays valid. The nightly dream uses the same tool, so it keeps the same rules.
- **Skills** (`skills/`): `skill_manage` creates, edits, patches and deletes skills and their files. It checks each SKILL.md and keeps every replaced or deleted file under `skill-review/versions/<skill>/`. `skills_list` shows the current skills; a new one loads from the next conversation on.
- **Other files**: `read_file`, `edit` and `write_file`. `write_file` replaces an existing file only after Cara read all of it, unchanged since.

The file tools refuse the memory files, `DREAMS.md` and `skills/`, so no change bypasses those rules. The shell runs any program, as in Hermes Agent, so it is no security boundary for them.

## Bundles and tool output

Each MCP server in a bundle's `bundle.yaml` can opt into two features. Set `skills: true` only if the server supports MCP skills. Otherwise the bundle cannot start. Set `server_instructions: true` to include a trusted server's instructions in Cara's prompt. Both options default to false and work for local and HTTP servers.

With [tool search](setup.md#tool-search) enabled, Cara defers schemas for both local and HTTP servers by default. Keep a frequently used server's tools direct with `deferred: false` on its entry in `bundle.yaml`. For example, this bundle keeps the calendar direct and puts the archive behind search.

```yaml
description: Look up events and archived documents.
mcp_servers:
  - name: calendar
    command: calendar-mcp
    deferred: false
  - name: archive
    url: https://archive.example.org/mcp
```

Re-enable the bundle after editing it. The `deferred` flag only affects how the model sees the tools. Cara still connects to the server when the bundle loads, and `include_tools` still limits which tools are available. A bundle cannot turn on search by setting `deferred: true`.

Cara can check why a tool is unavailable with `explain_tool` and inspect the active plugins and services without running the tool. Long tool results include a preview and a path for reading more with `read_tool_output`. A preview alone never authorizes replacing a file.

## Upgrading conversations to Harnessed 0.38

Cara starts with an empty conversation history in `conversations.sqlite3` and leaves the old `threads.sqlite3` untouched. Memory files, skills, reminders and routines stay in place.

After a restart Cara waits for a new request. She discards interrupted work when reopening the session so an unconfirmed voice command cannot run unexpectedly. Check the result of an interrupted action before asking her to repeat it.

Only human input goes into the index of your messages. Prompts from timers, routines and background work remain available to the model. The skill reviewer reads completed user turns and their tool results.

## Nightly dream

Each night after `dreaming.dreams_at`, Cara reads what you said in the day's threads and adds lasting facts to `USER.md` and `MEMORY.md`. `DREAMS.md` lists every change with the messages behind it.

## Skill review

After two quiet minutes in a thread, Cara's selected model reviews the completed user turns in the background. It sees a short transcript with tool calls and results, can read more of the thread, and decides whether to edit an existing workspace skill. Later turns can continue while the review runs.

Replaced instructions are kept under `~/.cara/skill-review/versions/<skill>/`. Set `skill_review.idle_delay_seconds` in `cara.yml` to change the delay, or set it to `null` to disable reviews. Tracking starts with turns recorded by this version. Pending work resumes after a restart.

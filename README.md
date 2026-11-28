# Cara

Cara is starting fresh. [vision.md](vision.md) describes the product ambition and technical qualities that guide the new implementation. The technology stack and architecture remain open.

## Repository contents

- [vision.md](vision.md): the product and technical vision, including room-aware interaction, integrations, persistent tasks, and subagent coordination.
- [libs/voice](libs/voice): the previous voice package, preserved unchanged with its source, tests, and assets as a reference.
- [AGENTS.md](AGENTS.md): repository instructions for coding agents.

The retained voice package depends on components from the archived implementation, including generated Gateway clients and the former workspace configuration. It is a reference for the rewrite and is not a standalone runnable application in this repository state.

## Hermes Agent terminal chat

With `uv` and a configured Hermes Agent installation, run the chat from the repo root.

```sh
hermes acp --check
uv run examples/hermes_acp_chat.py
```

The standalone client launches `hermes acp` and uses the ACP Python SDK over stdio. It initializes the connection, opens a session with the current directory, and streams text updates from each prompt. All prompts in one run share that session. Type `/exit` or press Ctrl+C to quit. The client declines ACP tool approval requests. [Client source](examples/hermes_acp_chat.py) · [ACP Python SDK](https://agentclientprotocol.github.io/python-sdk/quickstart/)

Hermes uses the launcher's profile and provider configuration. Run `hermes model` on the Hermes host if you still need to configure a provider. If `hermes acp --check` fails, follow the [Hermes ACP setup guide](https://hermes-agent.nousresearch.com/docs/user-guide/features/acp).

Pass a custom launch command after `--` to select a profile or use an existing Hermes installation over SSH. For SSH, use a host alias you can already connect to and set `--cwd` to an absolute path on that host.

```sh
uv run examples/hermes_acp_chat.py -- hermes -p my-profile acp
uv run examples/hermes_acp_chat.py --cwd /home/me/project -- ssh -T my-hermes /home/me/.local/bin/hermes acp
```

## Archived implementation

The complete implementation before the rewrite is preserved under:

- Branch: `codex/archive/pre-rewrite-2026-10-30`
- Annotated tag: `archive/pre-rewrite-2026-10-30`

The archive includes the local room integration specification changes. Its snapshot's second parent also preserves the original staged state.

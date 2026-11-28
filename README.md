# Cara

Cara is starting fresh. [vision.md](vision.md) describes the product ambition and technical qualities that guide the new implementation. The technology stack and architecture remain open.

## Repository contents

- [vision.md](vision.md): the product and technical vision, including room-aware interaction, integrations, persistent tasks, and subagent coordination.
- [libs/voice](libs/voice/README.md) runs the device-side voice client. It streams speech through Deepgram using Vocalbin and talks to Hermes Agent over ACP.
- [AGENTS.md](AGENTS.md): repository instructions for coding agents.

With a configured Hermes installation and `DEEPGRAM_API_KEY`, start the client from this directory with `uv run --project libs/voice --python 3.14 cara-voice`. Say “Hey Mycroft” to begin.

## Archived implementation

The complete implementation before the rewrite is preserved under:

- Branch: `codex/archive/pre-rewrite-2026-10-30`
- Annotated tag: `archive/pre-rewrite-2026-10-30`

The archive includes the local room integration specification changes. Its snapshot's second parent also preserves the original staged state.

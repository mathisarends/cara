#!/usr/bin/env sh
# Start Cara from the repository root.
#
#   scripts/start.sh          Cara listens for the wake word
#   scripts/start.sh chat     talk to Cara in the terminal
#
# Variables in .env (API keys, HUE_*, ...) are passed to Cara when the file exists.
set -eu

repo_root="$(cd "$(dirname "$0")/.." && pwd)"
cd "$repo_root"

if [ -f .env ]; then
    exec uv run --env-file .env python -m cara "$@"
fi

exec uv run python -m cara "$@"

#!/usr/bin/env bash
# One-command first run: sync, optional setup wizard, doctor, the no-key demo, next steps.
set -euo pipefail
cd "$(dirname "$0")"

if ! command -v uv >/dev/null 2>&1; then
  echo "uv is required (it also installs the right Python). Install it with:"
  echo "  curl -LsSf https://astral.sh/uv/install.sh | sh"
  echo "then open a new terminal and run ./start.sh again."
  exit 1
fi

uv sync --quiet

KEYS="$HOME/.config/keystone/keys.env"
if [ ! -f "$KEYS" ]; then
  uv run keystone setup
else
  echo "Setup already done ($KEYS). Re-run it any time: uv run keystone setup"
fi

uv run keystone doctor
uv run keystone demo

cat <<'NEXT'

Next:
  uv run keystone job "Chase every late submittal" --profile groq   # a job, real model
  uv run keystone story A3                                      # open a finished run as a story
  uv run keystone serve                                         # the MCP server for Claude Desktop
NEXT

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
if ! grep -qx "KEYSTONE_SETUP_DONE=1" "$KEYS" 2>/dev/null; then
  uv run keystone setup
else
  echo "Setup already done ($KEYS). Re-run it any time: uv run keystone setup"
fi

uv run keystone doctor
uv run keystone demo

PROFILE="$(sed -n 's/^KEYSTONE_PROFILE=//p' "$KEYS" 2>/dev/null | head -n 1)" || true
echo
echo "Next:"
echo "  uv run keystone job \"Chase every late submittal\"${PROFILE:+ --profile $PROFILE}   # a job, real model"
echo "  uv run keystone story A3     # open a finished run as a story"
echo "  uv run keystone serve        # the MCP server for Claude Desktop"

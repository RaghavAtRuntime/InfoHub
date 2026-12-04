#!/usr/bin/env bash
# Judge today's candidate pairs with a local model and push the results.
# Run by hand, or daily via launchd (see scripts/com.infohub.influence.plist).
set -euo pipefail
cd "$(dirname "$0")/.."
export PATH="/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin:$PATH"   # launchd starts with a bare PATH

git pull --rebase --autostash --quiet
# Ollama must be running (the Ollama app does this; or: ollama serve)
uv run infohub influence --push "$@"

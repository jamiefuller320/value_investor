#!/usr/bin/env bash
# Shared pre-push prep for engineering agent and hunter-fix automation.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
bash scripts/agent_push_merge_main.sh --fetch "$@"
if [ -x scripts/agent_push_ruff.sh ]; then
  AGENT_PUSH_AUTO_COMMIT_RUFF=1 bash scripts/agent_push_ruff.sh --fetch
fi
#!/usr/bin/env bash
# Pre-push scoped ruff autofix (engineering agent, hunter-fix, cloud agents).
# Applies ruff check --fix + ruff format on changed src/ and tests/ Python vs
# merge-base with origin/main, then verifies like CI validate.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
python3 -m value_investor.agent_push_ruff --base origin/main "$@"
if ! git diff --quiet -- src/ tests/ 2>/dev/null; then
  if [ "${AGENT_PUSH_AUTO_COMMIT_RUFF:-}" = "1" ]; then
    git add src/ tests/
    git commit -m "chore: ruff pre-push on changed Python files"
  else
    echo "agent_push_ruff: src/ or tests/ still dirty — commit fixes before push" >&2
    exit 1
  fi
fi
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
  BRANCH="$(git branch --show-current 2>/dev/null || true)"
  if [ "$BRANCH" = "main" ]; then
    echo "agent_push_ruff: refuse ruff auto-commit on main — workflow uses a feature branch + PR" >&2
    exit 1
  fi
  PLAN="$(python3 -m value_investor.agent_push_ruff --ruff-only-plan 2>/dev/null || true)"
  ELIGIBLE="$(printf '%s\n' "$PLAN" | awk -F: '/^eligible:/{print $2}')"
  INELIGIBLE="$(printf '%s\n' "$PLAN" | awk -F: '/^ineligible:/{print $2}')"
  if [ -n "$INELIGIBLE" ]; then
    echo "agent_push_ruff: non-ruff src/tests changes remain ($INELIGIBLE) — commit on a feature branch" >&2
    exit 1
  fi
  if [ -z "$ELIGIBLE" ]; then
    echo "agent_push_ruff: src/ or tests/ dirty but no ruff-only paths to commit" >&2
    exit 1
  fi
  export RUFF_COMMIT_MSG="chore: ruff pre-push on changed Python files"
  python3 -c "import os; from value_investor.agent_push_commit import assert_agent_push_commit_message; assert_agent_push_commit_message(os.environ['RUFF_COMMIT_MSG'], context='agent_push_ruff')"
  IFS=',' read -r -a RUFF_PATHS <<< "$ELIGIBLE"
  git add -- "${RUFF_PATHS[@]}"
  if git diff --cached --quiet; then
    echo "agent_push_ruff: nothing staged after ruff-only plan" >&2
    exit 1
  fi
  git commit -m "$RUFF_COMMIT_MSG"
  else
    echo "agent_push_ruff: src/ or tests/ still dirty — commit fixes before push" >&2
    exit 1
  fi
fi
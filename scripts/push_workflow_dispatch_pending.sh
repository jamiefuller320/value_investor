#!/usr/bin/env bash
# Commit docs/data/workflow_dispatch_pending.json with origin merge-union + push retry.
#
# Optional first arg: workflow file to flush before push (e.g. ingest-loop.yml).
set -euo pipefail

_FLUSH_WORKFLOW="${1:-}"
_FLUSH_SOURCE="${FLUSH_SOURCE:-workflow-dispatch-pending-push}"
PENDING_PATH="docs/data/workflow_dispatch_pending.json"

if [ -n "$_FLUSH_WORKFLOW" ]; then
  ftse-workflow-dispatch flush \
    --workflow "$_FLUSH_WORKFLOW" \
    --source "$_FLUSH_SOURCE" \
    --exclude-run-id "${GITHUB_RUN_ID:-}" \
    --json || true
fi

REMOTE_SNAPSHOT="$(mktemp)"
export REMOTE_SNAPSHOT
trap 'rm -f "$REMOTE_SNAPSHOT"' EXIT

git fetch origin main --depth=1 2>/dev/null || git fetch origin main 2>/dev/null || true
if git show "origin/main:${PENDING_PATH}" >"$REMOTE_SNAPSHOT" 2>/dev/null; then
  python3 - <<'PY'
import os
from pathlib import Path
from value_investor.workflow_dispatch_coalesce import reconcile_pending_with_remote
reconcile_pending_with_remote(
    local_path=Path("docs/data/workflow_dispatch_pending.json"),
    remote_path=Path(os.environ["REMOTE_SNAPSHOT"]),
)
PY
fi

if [ ! -e "$PENDING_PATH" ]; then
  echo "No workflow dispatch pending file"
  exit 0
fi

if git diff --quiet HEAD -- "$PENDING_PATH" 2>/dev/null && git diff --quiet -- "$PENDING_PATH" 2>/dev/null; then
  echo "Workflow dispatch pending unchanged — skip push"
  exit 0
fi

export GHA_COMMIT_OWNED="$PENDING_PATH"
export COMMIT_MESSAGE="${COMMIT_MESSAGE:-chore: workflow dispatch pending queue [skip ci]}"
export GHA_COMMIT_LABEL="${GHA_COMMIT_LABEL:-Workflow dispatch pending}"
exec bash "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/gha_commit_artifacts.sh"
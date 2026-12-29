#!/usr/bin/env bash
# Dispatch any GitHub Actions workflow via workflow_dispatch (for cron-job.org etc.).
#
# Required:
#   WORKFLOW_DISPATCH_PAT — fine-grained PAT with Actions: write on the repo
#   WORKFLOW    — workflow file name (e.g. analysis-review.yml, ingest-loop.yml)
# Optional:
#   REPO        — owner/name (default: jamiefuller320/value_investor)
#   REF         — git ref (default: main)
#   INPUTS_JSON — JSON object for workflow inputs (default: {})
#
# Serial ingest lanes use ftse-workflow-dispatch so a busy lane queues intent
# instead of creating a GitHub run that cancels queued siblings.
#
# Examples:
#   WORKFLOW=ingest-loop.yml ./scripts/dispatch_github_workflow.sh
#   WORKFLOW=analysis-review.yml WORKFLOW_DISPATCH_PAT=… ./scripts/dispatch_github_workflow.sh
#   WORKFLOW=ingest-loop.yml INPUTS_JSON='{"force":"true","max_targets":"8"}' ./scripts/dispatch_github_workflow.sh
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=resolve_workflow_pat.sh
source "${SCRIPT_DIR}/resolve_workflow_pat.sh"

REPO="${REPO:-jamiefuller320/value_investor}"
WORKFLOW="${WORKFLOW:?WORKFLOW is required (e.g. analysis-review.yml)}"
REF="${REF:-main}"
INPUTS_JSON="${INPUTS_JSON-"{}"}"
SOURCE="${SOURCE:-dispatch_github_workflow.sh}"

WORKFLOW_PAT="$(resolve_workflow_pat)" || exit 1

_serial_coalesce() {
  case "$1" in
    ingest-loop.yml|euro-ingest-loop.yml|library-ingest-sprint.yml|library-ingest-sprint-2.yml|library-ingest-maintenance.yml)
      return 0
      ;;
    *)
      return 1
      ;;
  esac
}

if _serial_coalesce "$WORKFLOW"; then
  export GITHUB_REPOSITORY="$REPO"
  export WORKFLOW_DISPATCH_PAT="$WORKFLOW_PAT"
  export GH_TOKEN="${GH_TOKEN:-$WORKFLOW_PAT}"
  ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
  if ! command -v ftse-workflow-dispatch >/dev/null 2>&1; then
    pip install -e "${ROOT}" -q
  fi
  echo "coalesced workflow_dispatch ${WORKFLOW} ref=${REF} inputs=${INPUTS_JSON}"
  ftse-workflow-dispatch run \
    --workflow "$WORKFLOW" \
    --inputs-json "$INPUTS_JSON" \
    --source "$SOURCE" \
    --json
  echo "Check: https://github.com/${REPO}/actions/workflows/${WORKFLOW}"
  exit 0
fi

API="https://api.github.com/repos/${REPO}"
AUTH=( -H "Accept: application/vnd.github+json" -H "Authorization: Bearer ${WORKFLOW_PAT}" )

echo "workflow_dispatch ${WORKFLOW} ref=${REF} inputs=${INPUTS_JSON}"
curl -sS -X POST "${AUTH[@]}" \
  "${API}/actions/workflows/${WORKFLOW}/dispatches" \
  -d "{\"ref\":\"${REF}\",\"inputs\":${INPUTS_JSON}}"

echo
echo "Dispatched. Check: https://github.com/${REPO}/actions/workflows/${WORKFLOW}"

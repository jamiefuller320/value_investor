#!/usr/bin/env bash
# Commit last-applied cron import fingerprints onto latest origin/main.
#
# Thin wrapper around scripts/gha_commit_artifacts.sh (merge-union push retry).
#
# Usage: bash scripts/gha_commit_cron_import_state.sh

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

export GHA_COMMIT_OWNED="${GHA_COMMIT_OWNED:-docs/ops/cron_job_import_state.json}"
export COMMIT_MESSAGE="${COMMIT_MESSAGE:-chore: cron import last-applied fingerprints [skip ci]}"
export GHA_COMMIT_LABEL="${GHA_COMMIT_LABEL:-Cron import state}"

exec bash "$SCRIPT_DIR/gha_commit_artifacts.sh"
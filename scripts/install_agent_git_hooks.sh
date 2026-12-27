#!/usr/bin/env bash
# Point this clone at tracked git hooks (pre-push ruff for cloud agents).
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
chmod +x scripts/git-hooks/pre-push scripts/agent_push_ruff.sh
git config core.hooksPath scripts/git-hooks
echo "Installed agent git hooks at scripts/git-hooks (core.hooksPath)"
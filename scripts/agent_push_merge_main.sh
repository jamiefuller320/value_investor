#!/usr/bin/env bash
# Merge origin/main before agent/engineering pushes (stale-branch guard).
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
python3 -m value_investor.agent_push_merge_main --base origin/main "$@"
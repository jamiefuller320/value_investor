#!/usr/bin/env bash
# Push HEAD to a PR branch that may have moved.
#
# Fetch the remote tip and rebase onto it. A clean replay is pushed.
# If the rebase conflicts, or the branch keeps moving, print "skipped"
# and exit 0 — do not force-push. Other push failures exit 1.
#
#   push_branch_rebase.sh <branch> [remote]
# stdout: "pushed" or "skipped"
set -euo pipefail

BRANCH="${1:?branch required}"
REMOTE="${2:-origin}"
MAX_ATTEMPTS="${HUNTER_PUSH_ATTEMPTS:-5}"

_FAST_PUSH_LIB="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/gha_fast_push.sh"
# shellcheck source=scripts/gha_fast_push.sh
source "$_FAST_PUSH_LIB"

main_moved_message() {
  grep -E -q 'fetch first|cannot lock ref|non-fast-forward|remote contains work that you do' "$1"
}

git fetch "$REMOTE" "$BRANCH"

attempt=1
while [ "$attempt" -le "$MAX_ATTEMPTS" ]; do
  if ! git merge-base --is-ancestor "${REMOTE}/${BRANCH}" HEAD; then
    rebase_result="$(try_rebase_onto "${REMOTE}/${BRANCH}")"
    if [ "$rebase_result" != "ok" ]; then
      echo "hunter-fix: ${BRANCH} moved and rebase ${rebase_result}; skipping push" >&2
      echo skipped
      exit 0
    fi
  fi
  push_log="$(mktemp)"
  if git push "$REMOTE" "HEAD:${BRANCH}" >"$push_log" 2>&1; then
    cat "$push_log" >&2
    rm -f "$push_log"
    echo pushed
    exit 0
  fi
  cat "$push_log" >&2
  if ! main_moved_message "$push_log"; then
    rm -f "$push_log"
    echo "hunter-fix: push to ${BRANCH} failed" >&2
    exit 1
  fi
  rm -f "$push_log"
  echo "hunter-fix: ${BRANCH} moved under the push; rebasing" >&2
  git fetch "$REMOTE" "$BRANCH"
  fast_push_sleep "$attempt" "${HUNTER_PUSH_SLEEP_BASE:-0.5}" "${HUNTER_PUSH_SLEEP_CAP:-4}"
  attempt=$((attempt + 1))
done

echo "hunter-fix: ${BRANCH} kept moving; skipping push" >&2
echo skipped
exit 0

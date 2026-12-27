#!/usr/bin/env bash
# Push weekday ingest-loop artifacts to main with retry (handles concurrent automation).
#
# Only restore files this job actually dirtied. Checking out a full docs/data/
# stash overlay resurrects stale copies of allowlisted files (notably
# engineering_tasks.json) that concurrent engineering-queue commits advanced
# after the job started — that clobber blocked hunter auto-merge on 2026-09-11.
set -euo pipefail

_FAST_PUSH_LIB="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/gha_fast_push.sh"
# shellcheck source=scripts/gha_fast_push.sh
source "$_FAST_PUSH_LIB"

COMMIT_MESSAGE="${1:-chore: weekday ingest loop [skip ci]}"
MAX_ATTEMPTS="${MAX_ATTEMPTS:-4}"
# Main-moved rejections only. A hook or auth failure still uses MAX_ATTEMPTS.
# 12 Dec 2026 runs 48904804066 and 48941404934 each lost four fetch-first
# races (~45s per attempt) while other jobs kept landing on main. Retry by
# rebasing the commit that already exists; rebuild it only on a real conflict.
RACE_MAX_ATTEMPTS="${RACE_MAX_ATTEMPTS:-60}"

# Only these paths may be restored from the stash and committed.
INGEST_ARTIFACT_PATHS=(
  docs/data/ingest_health_log.json
  docs/data/ingest_improvement_summary.json
  docs/data/ingest_bootstrap_summary.json
  docs/data/ingest_discovery_scan_summary.json
  docs/data/ingest_discovery_curiosity.json
  docs/data/ingest_trials.json
  docs/data/engineering_tasks.json
  docs/data/research
  docs/data/ingest_backlog.json
  docs/data/workflow_dispatch_pending.json
  docs/data/xbrl_annual_eps.json
)

git_clean_state() {
  discard_unstashed_worktree
}

path_is_allowed() {
  local path="$1" prefix
  for prefix in "${INGEST_ARTIFACT_PATHS[@]}"; do
    case "$path" in
      "$prefix"|"$prefix"/*) return 0 ;;
    esac
  done
  return 1
}

allowed_dirty_list() {
  local path
  while IFS= read -r path; do
    [ -n "$path" ] || continue
    if path_is_allowed "$path"; then
      printf '%s\n' "$path"
    fi
  done < "$DIRTY_LIST"
}

# Stage only the files this job changed. `git add` of docs/data/research walks
# the whole tree and keeps the fetch-to-push gap open while the next commit lands.
stage_dirty_artifacts() {
  local allowed
  allowed="$(mktemp)"
  allowed_dirty_list >"$allowed"
  stage_listed_paths "$allowed"
  rm -f "$allowed"
}

# True when every path this job changed already matches HEAD (origin/main
# after the sync checkout).
artifacts_already_on_main() {
  local path
  while IFS= read -r path; do
    [ -n "$path" ] || continue
    if [ -e "$path" ] || [ -L "$path" ]; then
      if ! git cat-file -e "HEAD:$path" 2>/dev/null; then
        return 1
      fi
      if ! git diff --quiet HEAD -- "$path"; then
        return 1
      fi
    elif git cat-file -e "HEAD:$path" 2>/dev/null; then
      return 1
    fi
  done < "$DIRTY_LIST"
  return 0
}

finish_synced() {
  local ref="$1" reason="$2"
  echo "$reason"
  if [ -n "$ref" ]; then
    git stash drop "$ref" 2>/dev/null || true
  fi
  exit 0
}

skip_or_refuse() {
  local ref="$1" reason="$2"
  if artifacts_already_on_main; then
    finish_synced "$ref" "$reason"
  fi
  echo "Finished ingest artifacts are not on main; refusing to skip the commit" >&2
  exit 1
}

stage_ingest_artifacts() {
  local path
  for path in "${INGEST_ARTIFACT_PATHS[@]}"; do
    # Skip backlog here — handled with -u below so deletions stage.
    if [ "$path" = "docs/data/ingest_backlog.json" ]; then
      continue
    fi
    if [ -e "$path" ] || git ls-files --error-unmatch -- "$path" >/dev/null 2>&1; then
      git add -- "$path" 2>/dev/null || true
    fi
  done
  # -u stages updates and deletions (backlog is removed when a pass completes).
  if [ -e docs/data/ingest_backlog.json ] || git ls-files --error-unmatch docs/data/ingest_backlog.json >/dev/null 2>&1; then
    git add -u -- docs/data/ingest_backlog.json 2>/dev/null || true
  fi
}

collect_dirty_artifact_paths() {
  {
    git diff --name-only HEAD -- "${INGEST_ARTIFACT_PATHS[@]}"
    git ls-files --others --exclude-standard -- "${INGEST_ARTIFACT_PATHS[@]}"
  } | sort -u
}

stash_ref_for_label() {
  local label="$1"
  git stash list --format='%gd %s' | awk -v label="$label" 'index($0, label) { print $1; exit }'
}

STASH_LABEL="ingest-loop-artifacts-$(date +%s)"
DIRTY_LIST="$(mktemp)"
trap 'rm -f "$DIRTY_LIST" "${push_log:-}"' EXIT

REMOTE_PENDING="$(mktemp)"
if git fetch origin main --depth=1 2>/dev/null || git fetch origin main 2>/dev/null; then
  if git show "origin/main:docs/data/workflow_dispatch_pending.json" >"$REMOTE_PENDING" 2>/dev/null; then
    REMOTE_SNAPSHOT="$REMOTE_PENDING" python3 - <<'PY' || true
import os
from pathlib import Path
from value_investor.workflow_dispatch_coalesce import reconcile_pending_with_remote
reconcile_pending_with_remote(
    local_path=Path("docs/data/workflow_dispatch_pending.json"),
    remote_path=Path(os.environ["REMOTE_SNAPSHOT"]),
)
PY
  fi
fi
rm -f "$REMOTE_PENDING"

stage_ingest_artifacts
if git diff --cached --quiet && [ -z "$(git status --porcelain -- "${INGEST_ARTIFACT_PATHS[@]}" 2>/dev/null || true)" ]; then
  echo "No ingest artifact changes to push"
  exit 0
fi

collect_dirty_artifact_paths > "$DIRTY_LIST"
if [ ! -s "$DIRTY_LIST" ]; then
  echo "No ingest artifact changes to push"
  exit 0
fi
# Stash only paths this job dirtied. A whole docs/data stash can take minutes
# per overlay while main keeps moving (runs 50307476081 / 50334640215).
stash_push_path_list "$STASH_LABEL" "$DIRTY_LIST"
register_catalogue_merge_drivers

overlay_and_commit() {
  git_clean_state
  git fetch origin main
  git checkout -B main origin/main

  ref="$(stash_ref_for_label "$STASH_LABEL")"
  if [ -n "$ref" ]; then
    # Restore only files this job actually changed. Checking out the whole
    # stash tree would clobber concurrent engineering_tasks.json updates.
    local plain
    plain="$(mktemp)"
    allowed_dirty_list >"$plain"
    restore_paths_from_ref "$ref" "$plain"
    rm -f "$plain"
  fi

  stage_dirty_artifacts
  if git diff --cached --quiet; then
    skip_or_refuse "${ref:-}" \
      "No ingest artifact changes after sync — finished artifacts already on main"
  fi

  while IFS= read -r path; do
    [ -z "$path" ] && continue
    if ! path_is_allowed "$path"; then
      echo "Refusing to commit non-ingest path from stash overlay: $path" >&2
      git reset HEAD -- "$path" >/dev/null 2>&1 || true
      git checkout -- "$path" 2>/dev/null || true
    fi
  done < <(git diff --cached --name-only)

  if git diff --cached --quiet; then
    skip_or_refuse "${ref:-}" \
      "No ingest artifact changes after allowlist filter — finished artifacts already on main"
  fi

  git commit -m "$COMMIT_MESSAGE"
}

attempt=1
race_attempt=0
need_overlay=1
report_rebase_ms=0
while [ "$attempt" -le "$MAX_ATTEMPTS" ]; do
  if [ "$race_attempt" -gt 0 ]; then
    echo "Push attempt $((race_attempt + 1))/$RACE_MAX_ATTEMPTS after main moved"
  else
    echo "Push attempt $attempt/$MAX_ATTEMPTS"
  fi
  if [ "$need_overlay" -eq 1 ]; then
    overlay_and_commit
    need_overlay=0
  fi
  push_log="$(mktemp)"
  if git push origin HEAD:main >"$push_log" 2>&1; then
    if [ "$report_rebase_ms" -eq 1 ]; then
      echo "rebase-retry-ms=$(( $(_epoch_ms) - rebase_started_ms ))"
    fi
    cat "$push_log"
    rm -f "$push_log"
    echo "Ingest artifacts pushed to main"
    if [ -n "${ref:-}" ]; then
      git stash drop "$ref" 2>/dev/null || true
    fi
    exit 0
  fi
  cat "$push_log" >&2

  if main_moved_under_push "$push_log"; then
    rm -f "$push_log"
    race_attempt=$((race_attempt + 1))
    if [ "$race_attempt" -ge "$RACE_MAX_ATTEMPTS" ]; then
      echo "Failed to push ingest artifacts after $RACE_MAX_ATTEMPTS attempts while main moved" >&2
      exit 1
    fi
    echo "Main moved — retrying so the finished ingest artifacts are not dropped"
    fast_push_sleep "$race_attempt" "${RACE_RETRY_SLEEP:-0.5}" "${RACE_RETRY_SLEEP_CAP:-8}"
    rebase_started_ms="$(_epoch_ms)"
    git fetch origin main
    rebase_result="$(try_rebase_onto origin/main)"
    if [ "$rebase_result" = "ok" ]; then
      need_overlay=0
      report_rebase_ms=1
    else
      echo "overlay fallback (${rebase_result})" >&2
      need_overlay=1
      report_rebase_ms=0
    fi
    continue
  fi

  rm -f "$push_log"
  if [ "$attempt" -ge "$MAX_ATTEMPTS" ]; then
    echo "Failed to push ingest artifacts after $MAX_ATTEMPTS attempts" >&2
    exit 1
  fi
  echo "Push failed — retrying after backoff"
  sleep "${PUSH_BACKOFF_SECONDS:-$((4 * attempt))}"
  need_overlay=1
  attempt=$((attempt + 1))
done

echo "Failed to push ingest artifacts after $MAX_ATTEMPTS attempts" >&2
exit 1

#!/usr/bin/env bash
# Push library ingest artifacts to main with retry (handles concurrent automation).
#
# The 2026-09-03 euro-ingest-loop failure left docs/data/engineering_tasks.json
# dirty and unstashed, so `git checkout -B main origin/main` aborted. Stash every
# allowlisted path, then restore only files this job actually changed so a
# concurrent engineering-queue update is not clobbered.
#
# Catalogue screens and handoff buys also commit through this script. On
# 23 Nov 2026 a finished BWA screen (run 45187088011) and a finished AROW buy
# (run 45163550295) were rejected four times — fetch first / cannot lock ref.
# The commit is made once. A main-moved rejection rebases that commit onto
# origin/main (catalogue JSON uses the union merge drivers) and pushes again.
# A real conflict falls back to the stash overlay. Stopping early drops the
# finished screen or buy.
set -euo pipefail

_FAST_PUSH_LIB="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/gha_fast_push.sh"
# shellcheck source=scripts/gha_fast_push.sh
source "$_FAST_PUSH_LIB"

COMMIT_MESSAGE="${1:-chore: euro_depth ingest loop [skip ci]}"
MAX_ATTEMPTS="${MAX_ATTEMPTS:-4}"
# Main-moved rejections only. A hook or auth failure still uses MAX_ATTEMPTS.
RACE_MAX_ATTEMPTS="${RACE_MAX_ATTEMPTS:-40}"

# Only these paths may be restored from the stash and committed.
LIBRARY_INGEST_ARTIFACT_PATHS=(
  docs/data/library
  docs/data/engineering_tasks.json
  docs/data/ingest_gap_closure_runs.json
  docs/data/ingest_deviations.json
  docs/data/market_status.json
  docs/data/agent_usage
)

USAGE_DIR="docs/data/agent_usage"
USAGE_SNAPSHOT=""
if [ -d "$USAGE_DIR" ]; then
  USAGE_SNAPSHOT="$(mktemp -d)"
  cp -a "$USAGE_DIR/." "$USAGE_SNAPSHOT/"
fi

restore_usage_shards() {
  git checkout HEAD -- "$USAGE_DIR" 2>/dev/null || true
  if [ -n "$USAGE_SNAPSHOT" ] && [ -d "$USAGE_SNAPSHOT" ]; then
    mkdir -p "$USAGE_DIR"
    cp -a "$USAGE_SNAPSHOT/." "$USAGE_DIR/"
  fi
}

git_clean_state() {
  git merge --abort 2>/dev/null || true
  git rebase --abort 2>/dev/null || true
  if [ -n "$(git diff --name-only --diff-filter=U 2>/dev/null || true)" ]; then
    git reset --hard HEAD
  fi
}

path_is_allowed() {
  local path="$1" prefix
  for prefix in "${LIBRARY_INGEST_ARTIFACT_PATHS[@]}"; do
    case "$path" in
      "$prefix"|"$prefix"/*) return 0 ;;
    esac
  done
  return 1
}

# Two lanes commit catalogue_explorer.json. Restoring one copy wholesale would
# drop the other lane's cursor or a finished ingest. Merge the origin file
# (already checked out) with the stashed copy.
CATALOGUE_STATE="docs/data/library/catalogue_explorer.json"
HOME_LISTINGS_STATE="docs/data/library/catalogue_home_listings.json"

restore_artifact() {
  local path="$1" ref="$2"
  if [ "$path" != "$CATALOGUE_STATE" ] && [ "$path" != "$HOME_LISTINGS_STATE" ]; then
    git checkout "$ref" -- "$path" 2>/dev/null || true
    return
  fi
  local base_tmp incoming_tmp src_root merge_kind
  base_tmp="$(mktemp)"
  incoming_tmp="$(mktemp)"
  merge_kind="explorer"
  if [ "$path" = "$HOME_LISTINGS_STATE" ]; then
    merge_kind="home"
  fi
  if [ -f "$path" ]; then
    cp "$path" "$base_tmp"
  elif [ "$merge_kind" = "home" ]; then
    printf '%s\n' '{"schema_version":1,"rows":{}}' > "$base_tmp"
  else
    printf '%s\n' '{"schema_version":1,"completed":[],"runs":[],"handoffs":[]}' > "$base_tmp"
  fi
  if git cat-file -e "$ref:$path" 2>/dev/null; then
    git show "$ref:$path" > "$incoming_tmp"
  else
    cp "$base_tmp" "$incoming_tmp"
  fi
  src_root="$(cd "$(dirname "$0")/.." && pwd)"
  MERGE_KIND="$merge_kind" \
    PYTHONPATH="${src_root}/src${PYTHONPATH:+:$PYTHONPATH}" \
    python3 - "$base_tmp" "$incoming_tmp" "$path" <<'PY'
import os
import sys
from pathlib import Path

from value_investor.catalogue_explorer import merge_state_files
from value_investor.catalogue_home_listing import merge_home_listing_files

dest = Path(sys.argv[3])
if os.environ.get("MERGE_KIND") == "home":
    merge_home_listing_files(Path(sys.argv[1]), Path(sys.argv[2]), dest)
else:
    merge_state_files(Path(sys.argv[1]), Path(sys.argv[2]), dest)
PY
  rm -f "$base_tmp" "$incoming_tmp"
}

stage_library_ingest_artifacts() {
  local path
  for path in "${LIBRARY_INGEST_ARTIFACT_PATHS[@]}"; do
    if [ -e "$path" ] || git ls-files --error-unmatch -- "$path" >/dev/null 2>&1; then
      git add -- "$path" 2>/dev/null || true
    fi
  done
}

# Stage the files this job changed. Walking the whole library tree on every
# retry keeps the fetch-to-push gap open while the next catalogue screen lands.
stage_dirty_artifacts() {
  local path allowed
  allowed="$(mktemp)"
  while IFS= read -r path; do
    [ -n "$path" ] || continue
    if path_is_allowed "$path"; then
      printf '%s\n' "$path" >>"$allowed"
    fi
  done < "$DIRTY_LIST"
  stage_listed_paths "$allowed"
  rm -f "$allowed"
  if [ -d "$USAGE_DIR" ]; then
    git add -- "$USAGE_DIR" 2>/dev/null || true
  fi
}

# True when every path this job changed already matches HEAD (origin/main
# after the sync checkout). A new screen or buy file that is not on HEAD
# must not take the empty-diff skip.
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

main_moved_under_push() {
  grep -E -q 'fetch first|cannot lock ref|non-fast-forward|remote contains work that you do' "$1"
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
  echo "Finished library artifacts are not on main; refusing to skip the commit" >&2
  exit 1
}

collect_dirty_artifact_paths() {
  {
    git diff --name-only HEAD -- "${LIBRARY_INGEST_ARTIFACT_PATHS[@]}"
    git ls-files --others --exclude-standard -- "${LIBRARY_INGEST_ARTIFACT_PATHS[@]}"
  } | sort -u
}

stash_ref_for_label() {
  local label="$1"
  git stash list --format='%gd %s' | awk -v label="$label" 'index($0, label) { print $1; exit }'
}

STASH_LABEL="library-ingest-artifacts-$(date +%s)"
DIRTY_LIST="$(mktemp)"
trap 'rm -f "$DIRTY_LIST" "${push_log:-}"' EXIT

stage_library_ingest_artifacts
if git diff --cached --quiet && [ -z "$(git status --porcelain -- "${LIBRARY_INGEST_ARTIFACT_PATHS[@]}" 2>/dev/null || true)" ]; then
  echo "No library ingest artifact changes to push"
  exit 0
fi

collect_dirty_artifact_paths > "$DIRTY_LIST"
# Stash the whole docs/data tree so leftover dirty files (ops_status, …)
# cannot fail `checkout -B main origin/main`. Restore is allowlisted + dirty-only.
git stash push -u -m "$STASH_LABEL" -- docs/data/
register_catalogue_merge_drivers

# Checkout latest main and commit the stashed job files once.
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
    while IFS= read -r path; do
      [ -z "$path" ] && continue
      path_is_allowed "$path" || continue
      if [ "$path" = "$CATALOGUE_STATE" ] || [ "$path" = "$HOME_LISTINGS_STATE" ]; then
        restore_artifact "$path" "$ref"
      else
        printf '%s\n' "$path" >>"$plain"
      fi
    done < "$DIRTY_LIST"
    restore_paths_from_ref "$ref" "$plain"
    rm -f "$plain"
  fi

  restore_usage_shards
  stage_dirty_artifacts
  if git diff --cached --quiet; then
    skip_or_refuse "${ref:-}" \
      "No library ingest artifact changes after sync — finished artifacts already on main"
  fi

  while IFS= read -r path; do
    [ -z "$path" ] && continue
    if ! path_is_allowed "$path"; then
      echo "Refusing to commit non-library-ingest path from stash overlay: $path" >&2
      git reset HEAD -- "$path" >/dev/null 2>&1 || true
      git checkout -- "$path" 2>/dev/null || true
    fi
  done < <(git diff --cached --name-only)

  if git diff --cached --quiet; then
    skip_or_refuse "${ref:-}" \
      "No library ingest artifact changes after allowlist filter — finished artifacts already on main"
  fi

  git commit -m "$COMMIT_MESSAGE"
}

finish_push() {
  local push_log="$1"
  cat "$push_log"
  rm -f "$push_log"
  echo "Library ingest artifacts pushed to main"
  if [ -n "${ref:-}" ]; then
    git stash drop "$ref" 2>/dev/null || true
  fi
  if [ "${DISPATCH_PAGES:-}" = "true" ]; then
    bash "$(dirname "$0")/dispatch_pages.sh" || echo "pages dispatch skipped"
  fi
  exit 0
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
    finish_push "$push_log"
  fi
  cat "$push_log" >&2

  if main_moved_under_push "$push_log"; then
    rm -f "$push_log"
    race_attempt=$((race_attempt + 1))
    if [ "$race_attempt" -ge "$RACE_MAX_ATTEMPTS" ]; then
      echo "Failed to push library ingest artifacts after $RACE_MAX_ATTEMPTS attempts while main moved" >&2
      exit 1
    fi
    echo "Main moved — retrying so the finished screen or buy is not dropped"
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
    echo "Failed to push library ingest artifacts after $MAX_ATTEMPTS attempts" >&2
    exit 1
  fi
  echo "Push failed — retrying after backoff"
  sleep "${PUSH_BACKOFF_SECONDS:-$((4 * attempt))}"
  need_overlay=1
  attempt=$((attempt + 1))
done

echo "Failed to push library ingest artifacts after $MAX_ATTEMPTS attempts" >&2
exit 1

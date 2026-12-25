#!/usr/bin/env bash
# Push weekday rememo artifacts to main with retry (handles concurrent automation).
set -euo pipefail

_FAST_PUSH_LIB="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/gha_fast_push.sh"
# shellcheck source=scripts/gha_fast_push.sh
source "$_FAST_PUSH_LIB"

COMMIT_MESSAGE="${1:-chore: weekday memo rememo [skip ci]}"
MAX_ATTEMPTS="${MAX_ATTEMPTS:-4}"
RACE_MAX_ATTEMPTS="${RACE_MAX_ATTEMPTS:-40}"

# Rememo publish updates research trees + latest.json; keep the allowlist tight so
# stash overlays cannot resurrect ops_status / automation from an older tip.
REMEMO_ARTIFACT_PATHS=(
  docs/data/weekday_memo_rememo_summary.json
  docs/data/agent_usage
  docs/data/latest.json
  docs/data/research
  docs/research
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

stage_rememo_artifacts() {
  local path
  for path in \
    docs/data/weekday_memo_rememo_summary.json \
    docs/data/agent_usage \
    docs/data/latest.json \
    docs/data/research \
    docs/research
  do
    if [ -e "$path" ]; then
      git add -- "$path"
    fi
  done
}

path_allowed() {
  local path="$1"
  local prefix
  for prefix in "${REMEMO_ARTIFACT_PATHS[@]}"; do
    case "$path" in
      "$prefix"|"$prefix"/*) return 0 ;;
    esac
  done
  return 1
}

collect_dirty_rememo_paths() {
  {
    git diff --name-only HEAD -- "${REMEMO_ARTIFACT_PATHS[@]}"
    git ls-files --others --exclude-standard -- "${REMEMO_ARTIFACT_PATHS[@]}"
  } | sort -u
}

allowed_dirty_list() {
  local path
  while IFS= read -r path; do
    [ -n "$path" ] || continue
    if path_allowed "$path"; then
      printf '%s\n' "$path"
    fi
  done <"$DIRTY_LIST"
}

stash_ref_for_label() {
  local label="$1"
  git stash list --format='%gd %s' | awk -v label="$label" 'index($0, label) { print $1; exit }'
}

STASH_LABEL="weekday-rememo-artifacts-$(date +%s)"
DIRTY_LIST="$(mktemp)"
trap 'rm -f "$DIRTY_LIST" "${push_log:-}"' EXIT

stage_rememo_artifacts
if git diff --cached --quiet && [ -z "$(git status --porcelain docs/data/ docs/research/ 2>/dev/null || true)" ]; then
  echo "No weekday rememo artifact changes to push"
  exit 0
fi

collect_dirty_rememo_paths >"$DIRTY_LIST"
if [ ! -s "$DIRTY_LIST" ]; then
  echo "No weekday rememo artifact changes to push"
  exit 0
fi

mapfile -t _STASH_PATHS <"$DIRTY_LIST"
git stash push -u -m "$STASH_LABEL" -- "${_STASH_PATHS[@]}"
register_catalogue_merge_drivers

overlay_and_commit() {
  git_clean_state
  git fetch origin main
  git checkout -B main origin/main

  local ref plain
  ref="$(stash_ref_for_label "$STASH_LABEL")"
  if [ -n "$ref" ]; then
    plain="$(mktemp)"
    allowed_dirty_list >"$plain"
    restore_paths_from_ref "$ref" "$plain"
    rm -f "$plain"
  fi

  restore_usage_shards
  stage_rememo_artifacts
  if git diff --cached --quiet; then
    echo "No weekday rememo artifact changes after sync"
    if [ -n "${ref:-}" ]; then
      git stash drop "$ref" 2>/dev/null || true
    fi
    exit 0
  fi

  while IFS= read -r path; do
    [ -z "$path" ] && continue
    if ! path_allowed "$path"; then
      echo "Refusing to commit non-rememo path from stash overlay: $path" >&2
      git reset HEAD -- "$path" >/dev/null 2>&1 || true
      git checkout -- "$path" 2>/dev/null || true
    fi
  done < <(git diff --cached --name-only)

  if git diff --cached --quiet; then
    echo "No weekday rememo artifact changes after allowlist filter"
    if [ -n "${ref:-}" ]; then
      git stash drop "$ref" 2>/dev/null || true
    fi
    exit 0
  fi

  git commit -m "$COMMIT_MESSAGE"
}

attempt=1
race_attempt=0
need_overlay=1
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
    cat "$push_log"
    rm -f "$push_log"
    echo "Weekday rememo artifacts pushed to main"
    ref="$(stash_ref_for_label "$STASH_LABEL")"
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
      echo "Failed to push weekday rememo artifacts after $RACE_MAX_ATTEMPTS attempts while main moved" >&2
      exit 1
    fi
    echo "Main moved — retrying weekday rememo push"
    fast_push_sleep "$race_attempt" "${RACE_RETRY_SLEEP:-0.5}" "${RACE_RETRY_SLEEP_CAP:-8}"
    git fetch origin main
    rebase_result="$(try_rebase_onto origin/main)"
    if [ "$rebase_result" = "ok" ]; then
      need_overlay=0
    else
      echo "overlay fallback (${rebase_result})" >&2
      need_overlay=1
    fi
    continue
  fi

  rm -f "$push_log"
  if [ "$attempt" -ge "$MAX_ATTEMPTS" ]; then
    echo "Failed to push weekday rememo artifacts after $MAX_ATTEMPTS attempts" >&2
    exit 1
  fi
  echo "Push failed — retrying after backoff"
  sleep "${PUSH_BACKOFF_SECONDS:-$((4 * attempt))}"
  need_overlay=1
  attempt=$((attempt + 1))
done

echo "Failed to push weekday rememo artifacts after $MAX_ATTEMPTS attempts" >&2
exit 1
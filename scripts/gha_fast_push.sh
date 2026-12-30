#!/usr/bin/env bash
# Shared fast-retry helpers for artifact pushes onto a moving main.
#
# A rejected push rebases the commit that already exists. The catalogue
# merge drivers union catalogue_explorer.json and catalogue_home_listings.json
# so those files are not a conflict. Callers fall back to their overlay
# path only when rebase stops on a real conflict or drops the commit.
#
# shellcheck shell=bash

_epoch_ms() {
  python3 -c 'import time; print(int(time.time() * 1000))'
}

# Exponential backoff with equal jitter. A base of 0 skips the sleep (tests).
# delay = min(cap, base * 2^(attempt-1)); sleep is half of that plus a random half.
fast_push_sleep() {
  local attempt="$1"
  local base="$2"
  local cap="$3"
  if [ "$base" = "0" ]; then
    return 0
  fi
  python3 - "$base" "$cap" "$attempt" <<'PY'
import random
import sys
import time

base = float(sys.argv[1])
cap = float(sys.argv[2])
attempt = max(1, int(sys.argv[3]))
delay = min(cap, base * (2 ** (attempt - 1)))
time.sleep(delay * 0.5 + random.random() * delay * 0.5)
PY
}

# Point catalogue JSON at the union drivers. info/attributes wins even when
# the commit being rebased does not yet contain .gitattributes.
register_catalogue_merge_drivers() {
  local root driver info
  root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
  driver="$root/scripts/git_merge_catalogue.py"
  if [ ! -f "$driver" ]; then
    return 0
  fi
  git config merge.catalogue-explorer.name "Union catalogue explorer state"
  git config merge.catalogue-explorer.driver \
    "python3 '$driver' explorer %O %A %B"
  git config merge.catalogue-home-listings.name "Union catalogue home listings"
  git config merge.catalogue-home-listings.driver \
    "python3 '$driver' home %O %A %B"
  info="$(git rev-parse --git-path info/attributes)"
  mkdir -p "$(dirname "$info")"
  if ! grep -qxF 'docs/data/library/catalogue_explorer.json merge=catalogue-explorer' "$info" 2>/dev/null; then
    printf '%s\n' 'docs/data/library/catalogue_explorer.json merge=catalogue-explorer' >>"$info"
  fi
  if ! grep -qxF 'docs/data/library/catalogue_home_listings.json merge=catalogue-home-listings' "$info" 2>/dev/null; then
    printf '%s\n' 'docs/data/library/catalogue_home_listings.json merge=catalogue-home-listings' >>"$info"
  fi
}

# Paths from <list> that can be restored from <ref>, one per line, in list order.
# Stash untracked paths live on stash^3, not stash^0 (ingest-loop run 51839567592).
paths_present_in_ref() {
  local ref="$1" list="$2"
  local path
  [ -s "$list" ] || return 0
  while IFS= read -r path; do
    [ -n "$path" ] || continue
    if git cat-file -e "${ref}:${path}" 2>/dev/null; then
      printf '%s\n' "$path"
      continue
    fi
    if [[ "$ref" == stash@* ]] && git cat-file -e "${ref}^3:${path}" 2>/dev/null; then
      printf '%s\n' "$path"
    fi
  done <"$list"
}

# Checkout many paths from one ref; batch first, then per-path (missing pathspec tolerant).
_restore_paths_batch_from_ref() {
  local ref="$1" list="$2" path
  [ -s "$list" ] || return 0
  if GIT_LITERAL_PATHSPECS=1 git checkout "$ref" --pathspec-from-file="$list" 2>/dev/null; then
    return 0
  fi
  while IFS= read -r path; do
    [ -n "$path" ] || continue
    if git checkout "$ref" -- "$path" 2>/dev/null; then
      continue
    fi
    echo "restore_paths_from_ref: skip unavailable path in ${ref}: ${path}" >&2
  done <"$list"
}

# Batch restore keeps library ingest overlays fast (test_overlay_fallback_…); stash^3
# paths are restored in a second batch so untracked bodies do not break stash^0 batch
# checkout (ingest-loop runs 51839567592–51872240549).
restore_paths_from_ref() {
  local ref="$1" list="$2"
  local present0 present3 path
  present0="$(mktemp)"
  present3="$(mktemp)"
  while IFS= read -r path; do
    [ -n "$path" ] || continue
    if git cat-file -e "${ref}:${path}" 2>/dev/null; then
      printf '%s\n' "$path" >>"$present0"
    elif [[ "$ref" == stash@* ]] && git cat-file -e "${ref}^3:${path}" 2>/dev/null; then
      printf '%s\n' "$path" >>"$present3"
    fi
  done <"$list"
  _restore_paths_batch_from_ref "$ref" "$present0"
  if [[ "$ref" == stash@* ]]; then
    _restore_paths_batch_from_ref "${ref}^3" "$present3"
  fi
  rm -f "$present0" "$present3"
}

stage_listed_paths() {
  local list="$1" existing missing path
  existing="$(mktemp)"
  missing="$(mktemp)"
  while IFS= read -r path; do
    [ -n "$path" ] || continue
    if [ -e "$path" ] || [ -L "$path" ]; then
      printf '%s\n' "$path" >>"$existing"
    else
      printf '%s\n' "$path" >>"$missing"
    fi
  done <"$list"
  if [ -s "$existing" ] &&
    ! GIT_LITERAL_PATHSPECS=1 git add --pathspec-from-file="$existing" 2>/dev/null; then
    while IFS= read -r path; do
      [ -n "$path" ] || continue
      if [ -e "$path" ] || [ -L "$path" ]; then
        git add -- "$path" 2>/dev/null || true
      fi
    done <"$existing"
  fi
  while IFS= read -r path; do
    git add -u -- "$path" 2>/dev/null || true
  done <"$missing"
  rm -f "$existing" "$missing"
}

# True when git push stderr indicates origin/main moved under us (retry with rebase).
main_moved_under_push() {
  grep -E -q 'fetch first|cannot lock ref|non-fast-forward|remote contains work that you do' "$1"
}

# Drop unstashed changes before syncing to origin/main. Partial stashes leave
# dirty ops_status / automation.json on the tree; checkout -B would abort without this.
discard_unstashed_worktree() {
  git merge --abort 2>/dev/null || true
  git rebase --abort 2>/dev/null || true
  git reset --hard HEAD
  git clean -fd -- docs/data/ docs/research/ 2>/dev/null || true
}

_dedupe_bash_array() {
  local -n _arr=$1
  local -A _seen=()
  local -a _out=()
  local _item
  for _item in "${_arr[@]}"; do
    [ -n "${_seen[$_item]+x}" ] && continue
    _seen["$_item"]=1
    _out+=("$_item")
  done
  _arr=("${_out[@]}")
}

# Narrowest pathspec safe for `git stash push`: the file/symlink itself, or the
# deepest directory that still exists for a deletion (staged or not). Passing a
# missing file path fails after the stash (ingest-loop run 51872240549).
stash_pathspec_for_dirty_path() {
  local path="$1"
  local parent spec

  if [ -z "$path" ]; then
    return 1
  fi
  if [ -e "$path" ] || [ -L "$path" ]; then
    printf '%s' "$path"
    return 0
  fi
  git add -u -- "$path" 2>/dev/null || true
  if [ -e "$path" ] || [ -L "$path" ]; then
    printf '%s' "$path"
    return 0
  fi
  parent="$path"
  while [ "$parent" != "." ]; do
    parent="$(dirname "$parent")"
    if [ -d "$parent" ]; then
      printf '%s' "$parent"
      return 0
    fi
  done
  echo "stash_push_path_list: no existing parent for deleted path $path" >&2
  return 1
}

# Stash paths from a newline-separated dirty list (one spec per line).
stash_push_path_list() {
  local label="$1"
  local list_file="$2"
  local -a stash_args=()
  local path spec

  while IFS= read -r path; do
    [ -n "$path" ] || continue
    spec="$(stash_pathspec_for_dirty_path "$path")" || return 1
    stash_args+=("$spec")
  done <"$list_file"

  _dedupe_bash_array stash_args
  _prune_nested_stash_specs stash_args
  if [ "${#stash_args[@]}" -eq 0 ]; then
    echo "stash_push_path_list: empty stash set from $list_file" >&2
    return 1
  fi
  if ! git stash push -u -m "$label" -- "${stash_args[@]}"; then
    echo "stash_push_path_list: git stash push failed for: ${stash_args[*]}" >&2
    return 1
  fi
}

# Drop pathspecs shadowed by a parent directory spec (stale narrow + wide stash args).
_prune_nested_stash_specs() {
  local -n _specs=$1
  local -a pruned=()
  local spec other skip
  for spec in "${_specs[@]}"; do
    skip=0
    for other in "${_specs[@]}"; do
      [ "$spec" = "$other" ] && continue
      case "$spec" in
        "$other"/*) skip=1; break ;;
      esac
    done
    [ "$skip" -eq 0 ] && pruned+=("$spec")
  done
  _specs=("${pruned[@]}")
}

# Replay HEAD onto <onto>. Prints ok, conflict, or empty on stdout.
# --merge runs the catalogue union drivers. Rebase progress stays on stderr
# so the caller can capture the token.
try_rebase_onto() {
  local onto="$1"
  local onto_sha after after_tree onto_tree
  onto_sha="$(git rev-parse "$onto")"
  onto_tree="$(git rev-parse "${onto}^{tree}")"
  if ! GIT_EDITOR=: git rebase --merge --empty=drop "$onto" >&2; then
    git rebase --abort >/dev/null 2>&1 || true
    echo conflict
    return 0
  fi
  after="$(git rev-parse HEAD)"
  after_tree="$(git rev-parse 'HEAD^{tree}')"
  if [ "$after" = "$onto_sha" ] || [ "$after_tree" = "$onto_tree" ]; then
    echo empty
    return 0
  fi
  echo ok
}

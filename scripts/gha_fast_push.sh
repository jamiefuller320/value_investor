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

# Paths from <list> that are blobs in <ref>, one per line, in list order.
# A path missing from <ref> is left out, as a per-path checkout used to skip it.
paths_present_in_ref() {
  local ref="$1" list="$2"
  [ -s "$list" ] || return 0
  paste -d '\t' "$list" <(sed "s|^|${ref}:|" "$list" | git cat-file --batch-check='%(objecttype)') |
    awk -F '\t' '$2 == "blob" { print $1 }'
}

# One checkout and one add for every listed path. A per-path git call rewrites
# the ~216k-entry index each time: a 488-file overlay took ~5 minutes per push
# attempt (run 50532576876), so main always moved before the push.
restore_paths_from_ref() {
  local ref="$1" list="$2" present
  present="$(mktemp)"
  paths_present_in_ref "$ref" "$list" >"$present"
  if [ -s "$present" ] &&
    ! GIT_LITERAL_PATHSPECS=1 git checkout "$ref" --pathspec-from-file="$present" 2>/dev/null; then
    while IFS= read -r path; do
      git checkout "$ref" -- "$path" 2>/dev/null || true
    done <"$present"
  fi
  rm -f "$present"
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
      git add -- "$path" 2>/dev/null || true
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

# Stash paths from a newline-separated list. Only existing paths are passed
# individually; deletions make `git stash push` fail with "pathspec did not
# match" after the stash (ingest-loop run 51872240549, Dec 2026). Bundle
# docs/data/research when any listed research path is a deletion; stage other
# deletions and stash the narrowest parent that still exists.
stash_push_path_list() {
  local label="$1"
  local list_file="$2"
  local -a stash_args=()
  local research_use_tree=0
  local path

  while IFS= read -r path; do
    [ -n "$path" ] || continue
    case "$path" in
      docs/data/research|docs/data/research/*|docs/research|docs/research/*)
        if [ ! -e "$path" ] && [ ! -L "$path" ]; then
          research_use_tree=1
        elif [ "$research_use_tree" -eq 0 ]; then
          stash_args+=("$path")
        fi
        ;;
      *)
        if [ -e "$path" ] || [ -L "$path" ]; then
          stash_args+=("$path")
        else
          git add -u -- "$path" 2>/dev/null || true
          if [ -e "$path" ] || [ -L "$path" ]; then
            stash_args+=("$path")
          elif [ -e "$(dirname "$path")" ]; then
            stash_args+=("$(dirname "$path")")
          else
            echo "stash_push_path_list: cannot stash deleted path $path" >&2
            return 1
          fi
        fi
        ;;
    esac
  done <"$list_file"

  if [ "$research_use_tree" -eq 1 ]; then
    local -a merged=()
    local p
    for p in "${stash_args[@]}"; do
      case "$p" in
        docs/data/research|docs/data/research/*|docs/research|docs/research/*) continue ;;
        *) merged+=("$p") ;;
      esac
    done
    stash_args=("${merged[@]}" "docs/data/research")
    if [ -f "$list_file" ] && grep -q '^docs/research' "$list_file"; then
      stash_args+=("docs/research")
    fi
  fi

  _dedupe_bash_array stash_args
  if [ "${#stash_args[@]}" -eq 0 ]; then
    echo "stash_push_path_list: empty stash set from $list_file" >&2
    return 1
  fi
  git stash push -u -m "$label" -- "${stash_args[@]}"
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

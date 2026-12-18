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

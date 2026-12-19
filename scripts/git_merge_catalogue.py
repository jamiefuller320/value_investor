#!/usr/bin/env python3
"""Git merge driver for catalogue state files.

Git invokes this as ``git_merge_catalogue.py <explorer|home> %O %A %B``.
The union is written back to ``%A`` (the current side). Exit 0 when the
union is clean so a rebase can continue; exit 1 so the caller can fall
back to the overlay path.

During ``git rebase`` onto ``origin/main``, ``%A`` is the upstream file and
``%B`` is the commit being replayed. That matches ``merge_state_files`` /
``merge_home_listing_files`` (base, incoming, dest).
"""

from __future__ import annotations

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
_SRC = _ROOT / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))


def main(argv: list[str]) -> int:
    if len(argv) != 5:
        print(
            "usage: git_merge_catalogue.py <explorer|home> %O %A %B",
            file=sys.stderr,
        )
        return 1
    kind, _ancestor, current, other = argv[1:]
    dest = Path(current)
    try:
        if kind == "home":
            from value_investor.catalogue_home_listing import merge_home_listing_files

            merge_home_listing_files(Path(current), Path(other), dest)
        elif kind == "explorer":
            from value_investor.catalogue_explorer import merge_state_files

            merge_state_files(Path(current), Path(other), dest)
        else:
            print(f"unknown catalogue merge kind: {kind}", file=sys.stderr)
            return 1
    except Exception as exc:  # noqa: BLE001 — a driver failure must be a conflict
        print(f"catalogue merge driver failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))

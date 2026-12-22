#!/usr/bin/env python3
"""Validate docs/data/library/remote_manifest.json when present (L760 PR4)."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from value_investor.library_remote_manifest_ops import check_committed_manifest_schema  # noqa: E402


def main() -> int:
    errors = check_committed_manifest_schema()
    if not errors:
        print("OK — library remote manifest (skipped or valid)")
        return 0
    for row in errors:
        print(row, file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
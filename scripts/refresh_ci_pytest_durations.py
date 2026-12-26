#!/usr/bin/env python3
"""Aggregate pytest --durations=0 output into tests/ci_pytest_durations.json."""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path

_REPO = Path(__file__).resolve().parents[1]
DEFAULT_OUT = _REPO / "tests" / "ci_pytest_durations.json"
_LINE = re.compile(r"^\s*(?P<sec>\d+(?:\.\d+)?)s\s+(?:setup|call|teardown)\s+(?P<node>[^:]+)::")


def aggregate_durations(lines: list[str]) -> dict[str, float]:
    by_file: dict[str, float] = defaultdict(float)
    for line in lines:
        m = _LINE.match(line)
        if not m:
            continue
        node = m.group("node").replace("\\", "/")
        if not node.startswith("tests/"):
            continue
        by_file[node] += float(m.group("sec"))
    return dict(sorted(by_file.items()))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "log",
        nargs="?",
        type=Path,
        default=Path("-"),
        help="Pytest log (default: stdin) with --durations=0 lines",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=DEFAULT_OUT,
        help=f"Output JSON path (default: {DEFAULT_OUT.relative_to(_REPO)})",
    )
    parser.add_argument(
        "--marker",
        default="not live_network",
        help="Recorded in metadata (how the timings were collected)",
    )
    parser.add_argument(
        "--merge-existing",
        action="store_true",
        help=(
            "Keep per-module timings from the output file when absent from the log "
            "(nightly shard merge; avoids shrinking the store on missing shards)"
        ),
    )
    args = parser.parse_args(argv)

    text = args.log.read_text(encoding="utf-8") if args.log != Path("-") else sys.stdin.read()
    parsed = aggregate_durations(text.splitlines())
    existing: dict[str, float] = {}
    if args.merge_existing and args.out.is_file():
        try:
            payload_old = json.loads(args.out.read_text(encoding="utf-8"))
            raw = payload_old.get("durations")
            if isinstance(raw, dict):
                existing = {str(k): float(v) for k, v in raw.items()}
        except (json.JSONDecodeError, TypeError, ValueError):
            existing = {}

    if args.merge_existing and existing:
        durations = dict(sorted({**existing, **parsed}.items()))
    else:
        durations = parsed

    if not durations:
        print("no duration lines parsed", file=sys.stderr)
        return 1

    if args.merge_existing and parsed:
        kept = len(durations) - len(parsed)
        if kept:
            print(
                f"merge-existing: kept {kept} module(s) not present in log",
                file=sys.stderr,
            )

    payload = {
        "generated_at": datetime.now(UTC).replace(microsecond=0).isoformat(),
        "marker": args.marker,
        "unit": "seconds",
        "fallback_seconds": round(
            sorted(durations.values())[len(durations) // 2],
            3,
        ),
        "durations": durations,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"wrote {len(durations)} modules to {args.out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

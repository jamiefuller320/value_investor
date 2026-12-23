#!/usr/bin/env python3
"""Measure per-module pytest wall time (-m 'not live_network') for CI sharding."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, datetime
from pathlib import Path

_REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_REPO / "src"))

from value_investor.pytest_shard import discover_test_files  # noqa: E402

DEFAULT_OUT = _REPO / "tests" / "ci_pytest_durations.json"


def _time_one(path: str) -> tuple[str, float]:
    t0 = time.monotonic()
    subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-m", "not live_network", path],
        cwd=_REPO,
        capture_output=True,
        text=True,
    )
    return path, round(time.monotonic() - t0, 3)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workers", type=int, default=6)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args(argv)

    files = discover_test_files()
    durations: dict[str, float] = {}
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        futures = {pool.submit(_time_one, f): f for f in files}
        for i, fut in enumerate(as_completed(futures), 1):
            path, sec = fut.result()
            durations[path] = sec
            if i % 25 == 0 or i == len(files):
                print(f"{i}/{len(files)}", file=sys.stderr)

    vals = sorted(durations.values())
    payload = {
        "generated_at": datetime.now(UTC).replace(microsecond=0).isoformat(),
        "marker": "not live_network",
        "unit": "seconds",
        "method": "wall_clock_per_module",
        "fallback_seconds": vals[len(vals) // 2] if vals else 60.0,
        "durations": dict(sorted(durations.items())),
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"wrote {args.out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Harvest cron-job.org jobId lines from saved GHA workflow logs (offline).

Example (after saving logs while GitHub API is available):

  gh run view 51838662747 --repo jamiefuller320/value_investor --log \\
    | python3 scripts/harvest_cron_job_org_ids_from_gha_logs.py

Parses lines like ``updated: Title (jobId=123 enabled=true)``. Does not call
cron-job.org.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

_LINE = re.compile(
    r"(?:updated|created|already_disabled|disabled): (.+?) \(jobId=(\d+)",
)


def harvest(text: str) -> dict[str, int]:
    out: dict[str, int] = {}
    for m in _LINE.finditer(text):
        out[m.group(1)] = int(m.group(2))
    return out


def main(argv: list[str] | None = None) -> int:
    text = Path(argv[0]).read_text(encoding="utf-8") if argv else sys.stdin.read()
    rows = harvest(text)
    json.dump({"titles": rows}, sys.stdout, indent=2, sort_keys=True)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
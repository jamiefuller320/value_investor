#!/usr/bin/env python3
"""Inspect cron import payload fingerprints (debug / tests only).

Committed last-applied hashes live in docs/ops/cron_job_import_state.json and are
written only by import-ingest-crons after a successful PATCH/PUT — not by hand.

  python3 scripts/compute_cron_import_state.py --json
  python3 scripts/compute_cron_import_state.py --key dashboard-bridge
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
_PLACEHOLDER_PAT = "__WORKFLOW_DISPATCH_PAT_PLACEHOLDER__"


def _load_import_module():
    path = REPO_ROOT / "scripts/import_cron_jobs.py"
    spec = importlib.util.spec_from_file_location("_import_cron_jobs_state", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def payload_fingerprint(spec, mod) -> str:
    return mod._committed_fingerprint_placeholder(spec)


def intended_hashes(mod) -> dict[str, str]:
    return {spec.key: payload_fingerprint(spec, mod) for spec in mod._job_specs()}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Print intended import payload fingerprints (does not update committed state)"
    )
    parser.add_argument("--key", help="Single spec key to print")
    parser.add_argument("--json", action="store_true", help="Print JSON map to stdout")
    parser.add_argument(
        "--write",
        action="store_true",
        help=argparse.SUPPRESS,
    )
    args = parser.parse_args(argv)

    if args.write:
        print(
            "Refusing --write: docs/ops/cron_job_import_state.json is updated only by "
            "import-ingest-crons after a successful cron-job.org PATCH/PUT.",
            file=sys.stderr,
        )
        return 2

    mod = _load_import_module()
    hashes = intended_hashes(mod)
    if args.key:
        if args.key not in hashes:
            print(f"Unknown key: {args.key}", file=sys.stderr)
            return 1
        print(hashes[args.key])
        return 0
    if args.json:
        print(json.dumps(hashes, indent=2, sort_keys=True))
        return 0
    for key in sorted(hashes):
        print(f"{key}\t{hashes[key]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
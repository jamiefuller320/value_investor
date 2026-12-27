#!/usr/bin/env python3
"""Regenerate docs/ops/cron_job_import_state.json payload fingerprints.

Uses a stable PAT placeholder so committed hashes do not rotate when secrets
change. Run after schedule or dispatch-body edits to import_cron_jobs.py specs:

  python3 scripts/compute_cron_import_state.py --write
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
STATE_PATH = REPO_ROOT / "docs/ops/cron_job_import_state.json"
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
    payload = mod._build_job_payload(spec, _PLACEHOLDER_PAT)["job"]
    canonical = {
        "title": payload["title"],
        "url": payload["url"],
        "enabled": payload["enabled"],
        "requestMethod": payload["requestMethod"],
        "saveResponses": payload["saveResponses"],
        "schedule": payload["schedule"],
        "dispatch_body": json.loads(payload["extendedData"]["body"]),
    }
    blob = json.dumps(canonical, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def build_state(mod) -> dict[str, object]:
    return {
        "schema_version": 1,
        "pat_fingerprint_mode": "placeholder",
        "payload_sha256": {
            spec.key: payload_fingerprint(spec, mod) for spec in mod._job_specs()
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Compute cron import payload fingerprints")
    parser.add_argument(
        "--write",
        action="store_true",
        help=f"Write {STATE_PATH.relative_to(REPO_ROOT)}",
    )
    parser.add_argument("--json", action="store_true", help="Print JSON to stdout")
    args = parser.parse_args(argv)

    mod = _load_import_module()
    state = build_state(mod)
    text = json.dumps(state, indent=2) + "\n"
    if args.write:
        STATE_PATH.write_text(text, encoding="utf-8")
        print(f"Wrote {STATE_PATH}", file=sys.stderr)
    if args.json or not args.write:
        print(text, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
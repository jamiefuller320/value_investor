"""CLI for coalesced workflow_dispatch on serial ingest lanes."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from value_investor.workflow_dispatch_coalesce import (
    coalesced_dispatch_workflow,
    flush_pending_workflow_dispatch,
    normalize_workflow_inputs,
    uses_dispatch_coalesce,
)


def _parse_inputs_json(raw: str) -> dict[str, Any]:
    """Parse a JSON object from workflow_dispatch inputs_json.

    Bash ``${VAR:-{}}`` appends a stray ``}`` when ``VAR`` is set (``}}}`` tail).
    Accept the first decoded object when trailing junk remains (``raw_decode``).
    """
    text = (raw or "").strip() or "{}"
    decoder = json.JSONDecoder()
    try:
        data, end = decoder.raw_decode(text)
    except json.JSONDecodeError:
        data = json.loads(text)
        end = len(text)
    if not isinstance(data, dict):
        raise ValueError("inputs_json must be a JSON object")
    trailing = text[end:].strip()
    if trailing and trailing not in {"}", "}}"}:
        raise ValueError(f"inputs_json has unexpected trailing data: {trailing!r}")
    return data


def _inputs_from_args(pairs: list[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for item in pairs:
        if "=" not in item:
            raise ValueError(f"Expected key=value, got {item!r}")
        key, value = item.split("=", 1)
        key = key.strip()
        if not key:
            raise ValueError(f"Empty input key in {item!r}")
        out[key] = value
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Coalesced GitHub workflow_dispatch")
    sub = parser.add_subparsers(dest="command", required=True)

    run_p = sub.add_parser("run", help="Dispatch a workflow when the lane is idle")
    run_p.add_argument("--workflow", required=True, help="Workflow file (e.g. ingest-loop.yml)")
    run_p.add_argument(
        "--input",
        action="append",
        dest="inputs",
        default=[],
        metavar="KEY=VALUE",
        help="workflow_dispatch input (repeatable)",
    )
    run_p.add_argument("--inputs-json", default="", help="JSON object of workflow inputs")
    run_p.add_argument("--source", default="", help="Provenance label for pending queue rows")
    run_p.add_argument(
        "--exclude-run-id",
        type=int,
        default=None,
        help="Ignore this GitHub run id when checking lane occupancy (defaults to GITHUB_RUN_ID)",
    )
    run_p.add_argument("--ref", default="main")
    run_p.add_argument("--json", action="store_true")

    flush_p = sub.add_parser("flush", help="Dispatch the pending request when idle")
    flush_p.add_argument("--workflow", required=True)
    flush_p.add_argument("--source", default="flush")
    flush_p.add_argument("--exclude-run-id", type=int, default=None)
    flush_p.add_argument("--ref", default="main")
    flush_p.add_argument("--json", action="store_true")

    args = parser.parse_args(argv)

    if args.command == "run":
        inputs = _inputs_from_args(list(args.inputs or []))
        if args.inputs_json:
            inputs.update(normalize_workflow_inputs(_parse_inputs_json(args.inputs_json)))
        wf = str(args.workflow).strip()
        if not uses_dispatch_coalesce(wf):
            print(f"{wf} is not a serial coalesce workflow", file=sys.stderr)
            return 2
        result = coalesced_dispatch_workflow(
            wf,
            inputs,
            source=str(args.source or "cli"),
            ref=str(args.ref or "main"),
            exclude_run_id=args.exclude_run_id,
        )
    else:
        result = flush_pending_workflow_dispatch(
            str(args.workflow).strip(),
            source=str(args.source or "flush"),
            ref=str(args.ref or "main"),
            exclude_run_id=args.exclude_run_id,
        )

    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print(json.dumps(result))
    if isinstance(result, dict) and result.get("action") == "skipped":
        print(result.get("reason") or "workflow_dispatch skipped", file=sys.stderr)
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

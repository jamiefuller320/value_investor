"""CLI: fast cohesion gate and full committed-data invariant assessment."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from value_investor.committed_data_invariants import (
    assert_publish_cohesion_gate,
    assess_committed_data_invariants,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Check committed dashboard data invariants (read-only)"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    gate = sub.add_parser(
        "gate",
        help="Fast pre-commit publish cohesion gate (triangle + verdict inflation)",
    )
    gate.add_argument("--data-dir", type=Path, default=Path("docs/data"))
    gate.add_argument("--repo-root", type=Path, default=Path("."))
    gate.add_argument("--json", action="store_true")

    check = sub.add_parser("check", help="Full invariant assessment including pound-cap floor")
    check.add_argument("--data-dir", type=Path, default=Path("docs/data"))
    check.add_argument("--repo-root", type=Path, default=Path("."))
    check.add_argument("--json", action="store_true")
    check.add_argument(
        "--skip-pound-caps",
        action="store_true",
        help="Omit pound-cap coverage (gate-only subset)",
    )

    args = parser.parse_args(argv)

    if args.command == "gate":
        try:
            assert_publish_cohesion_gate(data_dir=args.data_dir, repo_root=args.repo_root)
        except ValueError as exc:
            if args.json:
                print(json.dumps({"ok": False, "error": str(exc)}, indent=2))
            else:
                print(str(exc), file=sys.stderr)
            return 1
        if args.json:
            print(json.dumps({"ok": True}, indent=2))
        else:
            print("publish cohesion gate ok")
        return 0

    report = assess_committed_data_invariants(
        repo_root=args.repo_root,
        data_dir=args.data_dir,
        skip_pound_caps=args.skip_pound_caps,
    )
    if args.json:
        print(json.dumps(report.to_dict(), indent=2))
    elif report.ok:
        print("committed data invariants ok")
    else:
        for row in report.issues:
            print(f"{row.check}: {row.detail}", file=sys.stderr)
    return 0 if report.ok else 1


if __name__ == "__main__":
    sys.exit(main())

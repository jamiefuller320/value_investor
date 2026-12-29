"""CLI: fast cohesion gate and full committed-data invariant assessment."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from value_investor.committed_artifact_pairs import assess_committed_artifact_pairs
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

    pairs = sub.add_parser(
        "check-pairs",
        help="Committed artifact pair gate (observe↔post_sale, ops_status lanes)",
    )
    pairs.add_argument("--data-dir", type=Path, default=Path("docs/data"))
    pairs.add_argument("--repo-root", type=Path, default=Path("."))
    pairs.add_argument("--json", action="store_true")
    pairs.add_argument(
        "--paths",
        nargs="*",
        default=None,
        help="Repo-relative paths in this commit; omit to check all applicable pairs on disk",
    )
    pairs.add_argument(
        "--paths-file",
        type=Path,
        default=None,
        help="Newline-separated repo-relative paths (for gha_commit_artifacts.sh)",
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

    if args.command == "check-pairs":
        touch: set[str] | None = None
        if args.paths_file is not None:
            lines = args.paths_file.read_text(encoding="utf-8").splitlines()
            touch = {line.strip() for line in lines if line.strip()}
        elif args.paths is not None:
            touch = set(args.paths)
        report = assess_committed_artifact_pairs(
            repo_root=args.repo_root,
            data_dir=args.data_dir,
            touch_paths=touch,
        )
        if args.json:
            print(json.dumps(report.to_dict(), indent=2))
        elif report.ok:
            print("committed artifact pairs ok")
        else:
            for row in report.issues:
                print(f"{row.check}: {row.detail}", file=sys.stderr)
        return 0 if report.ok else 1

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

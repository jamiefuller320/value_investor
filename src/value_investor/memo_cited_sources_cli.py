"""CLI for memo cited-source provenance audit (N289)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from value_investor.memo_cited_sources import audit_strategy_book_memos


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Audit strategy-book memo cited sources in git.")
    parser.add_argument("--repo-root", type=Path, default=Path.cwd())
    parser.add_argument("--json", action="store_true", help="Emit machine-readable report")
    args = parser.parse_args(argv)
    report = audit_strategy_book_memos(args.repo_root)
    if args.json:
        print(json.dumps(report.to_dict(), indent=2))
    else:
        print(
            f"memos={report.memos_scanned} cites={report.cited_total} gaps={len(report.gaps)}"
        )
        for job, count in sorted(report.by_job.items()):
            print(f"  {job}: {count}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
"""Keep Yahoo per-share income rows when a refetch stops returning them.

Since 2026-12-01 Yahoo omits ``Basic EPS``, ``Diluted EPS``, ``Basic Average
Shares`` and ``Diluted Average Shares`` from annual income statements for
non-US listings, while revenue, net income, cash flow and the balance sheet
still arrive. ``ingest_research_sources`` rewrites ``financials_annual.json`` on
every fetch, so the rows vanished from the stored file and the operating-decline
gate, fair value and share-count readers lost them.

``carry_forward_vendor_rows`` runs on each rewrite. For a fiscal year the new
payload has, a listed row the vendor did not return (absent, null or NaN) keeps
the value the previous file held for that year. A value the vendor did return
is never replaced. A fiscal year only the previous file had is not added back,
and a new fiscal year gets nothing. Each kept value is listed under the
top-level ``carried_forward`` key with its year, label, the ``fetched_at`` of the
fetch that returned it and reason ``vendor_row_missing``.

``backfill_file`` / the ``ftse-vendor-rows-backfill`` CLI restores the same rows
from the newest git-history version of each file that had them, for fiscal
years the current file still has, and records the source commit.

A fiscal year that first arrives in a refetch with none of the rows is listed
under ``per_share_rows_missing_new_years`` (year and first fetch), so a newly
reported year without EPS is told apart from older gaps.

``vendor_row_status`` and ``check_vendor_per_share_rows`` (ops monitor) report
names whose latest fiscal year has no vendor-returned row: carried forward, filled
from XBRL filings (``filled_from_xbrl``, see ``research.xbrl_annual_eps``), newly
reported without them, or an older gap. XBRL-filled values are never treated as
vendor rows: the backfill strips them from each history version first.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from typing import Any

from value_investor.quarterly_history_backfill import (
    HISTORY_UNAVAILABLE,
    STATEMENT_NAME,
    _dumps_like,
    _git,
    _git_blob,
    _git_versions,
    _parse_tickers,
    _repo_relpath,
    _ticker_from_path,
    collect_financials_paths,
)
from value_investor.research.xbrl_annual_eps import FILL_KEY as XBRL_FILL_KEY
from value_investor.research.xbrl_annual_eps import strip_xbrl_fills

CARRY_FORWARD_LABELS = (
    "Basic EPS",
    "Diluted EPS",
    "Basic Average Shares",
    "Diluted Average Shares",
)
CARRY_FORWARD_KEY = "carried_forward"
NEW_YEAR_MISSING_KEY = "per_share_rows_missing_new_years"
CARRY_FORWARD_STATEMENT = "income_statement"
REASON_VENDOR_ROW_MISSING = "vendor_row_missing"

USABLE_HISTORY = ("available", "shallow")
# Hourly ingest rewrites some files dozens of times a day.
BACKFILL_MAX_VERSIONS = 400

OPS_TITLE = "Vendor per-share rows on latest fiscal year (observe)"
OPS_STORE_FAILED_TITLE = "Vendor per-share rows check failed"


def _usable(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return math.isfinite(float(value))


def _statement(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {}
    block = payload.get(CARRY_FORWARD_STATEMENT)
    return block if isinstance(block, dict) else {}


def _carried_index(payload: Any) -> dict[tuple[str, str], dict[str, Any]]:
    if not isinstance(payload, dict):
        return {}
    rows = payload.get(CARRY_FORWARD_KEY)
    if not isinstance(rows, list):
        return {}
    index: dict[tuple[str, str], dict[str, Any]] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        year = str(row.get("year") or "").strip()
        label = str(row.get("label") or "").strip()
        if year and label:
            index[(year, label)] = dict(row)
    return index


def _ordered_entries(entries: dict[tuple[str, str], dict[str, Any]]) -> list[dict[str, Any]]:
    order = {label: i for i, label in enumerate(CARRY_FORWARD_LABELS)}
    keys = sorted(entries, key=lambda key: (-_year_sort(key[0]), order.get(key[1], 99), key[1]))
    return [entries[key] for key in keys]


def _year_sort(year: str) -> int:
    try:
        return int(str(year)[:4])
    except ValueError:
        return 0


def _source_entry(
    source: dict[str, Any],
    source_index: dict[tuple[str, str], dict[str, Any]],
    year: str,
    label: str,
    *,
    source_commit: str | None,
) -> dict[str, Any]:
    prior = source_index.get((year, label))
    if prior is not None:
        return prior
    entry: dict[str, Any] = {
        "year": year,
        "label": label,
        "source_fetched_at": source.get("fetched_at"),
        "reason": REASON_VENDOR_ROW_MISSING,
    }
    if source_commit:
        entry["source_commit"] = source_commit
    return entry


def _fill_from(
    target: dict[str, Any],
    source: Any,
    *,
    labels: tuple[str, ...],
    source_commit: str | None = None,
) -> list[tuple[str, str]]:
    """Fill missing rows on ``target`` (mutated) from ``source``. Returns filled keys."""

    target_rows = _statement(target)
    source_rows = _statement(source)
    if not target_rows or not source_rows:
        return []
    entries = _carried_index(target)
    source_index = _carried_index(source)
    filled: list[tuple[str, str]] = []
    for year, row in target_rows.items():
        if not isinstance(row, dict):
            continue
        prior_row = source_rows.get(year)
        if not isinstance(prior_row, dict):
            continue
        for label in labels:
            if _usable(row.get(label)):
                continue
            value = prior_row.get(label)
            if not _usable(value):
                continue
            row[label] = value
            entries[(str(year), label)] = _source_entry(
                source, source_index, str(year), label, source_commit=source_commit
            )
            filled.append((str(year), label))
    if entries:
        target[CARRY_FORWARD_KEY] = _ordered_entries(entries)
    return filled


def carry_forward_vendor_rows(
    existing: Any,
    incoming: Any,
    *,
    labels: tuple[str, ...] = CARRY_FORWARD_LABELS,
) -> dict[str, Any]:
    """Return ``incoming`` with per-share rows the vendor omitted kept from ``existing``.

    Only fiscal years on ``incoming`` are considered. Vendor values on ``incoming``
    always win; a carried entry is dropped once the vendor returns that row again.
    A fiscal year the previous file did not have that arrives with none of the rows
    is listed under ``NEW_YEAR_MISSING_KEY`` with the fetch that first brought it,
    until the vendor returns a row for it. Inputs are not mutated.
    """

    base = dict(incoming) if isinstance(incoming, dict) else {}
    base.pop(CARRY_FORWARD_KEY, None)
    base.pop(NEW_YEAR_MISSING_KEY, None)
    rows = _statement(base)
    if not rows:
        return base
    base[CARRY_FORWARD_STATEMENT] = {
        year: dict(row) if isinstance(row, dict) else row for year, row in rows.items()
    }
    _fill_from(base, existing, labels=labels)
    new_years = _new_years_missing(existing, base, labels=labels)
    if new_years:
        base[NEW_YEAR_MISSING_KEY] = new_years
    return base


def _new_years_missing(
    existing: Any, merged: dict[str, Any], *, labels: tuple[str, ...]
) -> list[dict[str, Any]]:
    previous_rows = _statement(existing)
    if not previous_rows:
        return []
    previous_marks = {
        str(row.get("year")): row
        for row in (existing.get(NEW_YEAR_MISSING_KEY) or [])
        if isinstance(row, dict) and row.get("year")
    }
    marks: list[dict[str, Any]] = []
    for year, row in _statement(merged).items():
        if not isinstance(row, dict) or any(_usable(row.get(label)) for label in labels):
            continue
        year = str(year)
        if year in previous_marks:
            marks.append(dict(previous_marks[year]))
        elif year not in previous_rows:
            marks.append({"year": year, "first_fetched_at": merged.get("fetched_at")})
    return sorted(marks, key=lambda mark: -_year_sort(mark["year"]))


def backfill_history_status(repo: Path) -> str:
    """``available``, ``shallow`` (usable, older versions may be out of reach) or unavailable.

    A shallow clone is usable here: versions are searched newest first and a row with no
    version in reach is left missing, so a shallow window can only restore less.
    """

    probe = _git(repo, "rev-parse", "--is-shallow-repository")
    if probe.returncode != 0:
        return HISTORY_UNAVAILABLE
    return "shallow" if probe.stdout.strip() == "true" else "available"


def backfill_file(
    path: Path,
    *,
    repo: Path,
    apply: bool,
    max_versions: int = BACKFILL_MAX_VERSIONS,
    history: str | None = None,
    labels: tuple[str, ...] = CARRY_FORWARD_LABELS,
) -> dict[str, Any]:
    """Restore omitted per-share rows on one file from its git history.

    Walks commits newest first; each missing (year, label) takes the value from the
    newest version that has it, for fiscal years the current file still has. Dry-run
    unless ``apply``. Returns a JSON-ready row.
    """

    resolved = Path(path)
    row: dict[str, Any] = {
        "ticker": _ticker_from_path(resolved),
        "path": str(resolved),
        "status": "unchanged",
        "missing_before": 0,
        "restored": 0,
        "versions": 0,
        "note": "",
    }
    if history is None:
        history = backfill_history_status(repo)
    if history not in USABLE_HISTORY:
        row["status"] = "history_unavailable"
        row["note"] = HISTORY_UNAVAILABLE
        return row
    if not resolved.is_file():
        row["status"] = "missing"
        return row
    try:
        original = resolved.read_text(encoding="utf-8")
        current = json.loads(original)
    except (OSError, UnicodeDecodeError, ValueError):
        row["status"] = "unreadable"
        return row
    if not isinstance(current, dict):
        row["status"] = "unreadable"
        return row

    missing = _missing_keys(current, labels)
    row["missing_before"] = len(missing)
    if not missing:
        return row
    relpath = _repo_relpath(repo, resolved)
    versions = _git_versions(repo, relpath, limit=max_versions) if relpath else None
    if versions is None:
        row["status"] = "history_unavailable"
        row["note"] = HISTORY_UNAVAILABLE
        return row
    row["versions"] = len(versions)

    restored: list[tuple[str, str]] = []
    for rev in versions:
        blob = _git_blob(repo, rev, relpath)
        if blob is None:
            continue
        blob = strip_xbrl_fills(blob)
        restored.extend(_fill_from(current, blob, labels=labels, source_commit=rev[:11]))
        if not _missing_keys(current, labels):
            break
    row["restored"] = len(restored)
    if not restored:
        return row
    row["status"] = "would_write"
    if apply:
        resolved.write_text(
            _dumps_like(current, trailing_newline=original.endswith("\n")), encoding="utf-8"
        )
        row["status"] = "wrote"
    return row


def _missing_keys(payload: dict[str, Any], labels: tuple[str, ...]) -> list[tuple[str, str]]:
    return [
        (str(year), label)
        for year, row in _statement(payload).items()
        if isinstance(row, dict)
        for label in labels
        if not _usable(row.get(label))
    ]


def research_financials_paths(
    data_dir: Path,
    *,
    tickers: list[str] | None = None,
    limit: int | None = None,
    include_library: bool = True,
) -> list[Path]:
    """Every FTSE research financials file, then library research files, unless tickers are named."""

    data_dir = Path(data_dir)
    if tickers:
        paths = collect_financials_paths(data_dir, tickers=tickers, include_library=include_library)
    else:
        paths = sorted((data_dir / "research").glob(f"*/sources/{STATEMENT_NAME}"))
        if include_library:
            paths.extend(
                sorted(
                    (data_dir / "library" / "markets").glob(
                        f"*/screen/research/*/sources/{STATEMENT_NAME}"
                    )
                )
            )
    if limit is not None and limit >= 0:
        return paths[:limit]
    return paths


def run_vendor_rows_backfill(
    *,
    data_dir: Path,
    repo: Path,
    tickers: list[str] | None = None,
    limit: int | None = None,
    include_library: bool = True,
    apply: bool = False,
    max_versions: int = BACKFILL_MAX_VERSIONS,
) -> dict[str, Any]:
    """Backfill each selected financials file. Dry-run unless ``apply`` is set."""

    history = backfill_history_status(repo)
    paths = research_financials_paths(
        data_dir, tickers=tickers, limit=limit, include_library=include_library
    )
    results = [
        backfill_file(
            path,
            repo=repo,
            apply=apply and history in USABLE_HISTORY,
            max_versions=max_versions,
            history=history,
        )
        for path in paths
    ]
    statuses = ("wrote", "would_write", "unchanged", "missing", "unreadable", "history_unavailable")
    summary = {status: sum(1 for r in results if r["status"] == status) for status in statuses}
    summary["files"] = len(results)
    summary["rows_restored"] = sum(int(r["restored"]) for r in results)
    return {
        "history": history,
        "apply": bool(apply),
        "summary": summary,
        "results": results,
    }


def format_backfill_text(report: dict[str, Any]) -> str:
    summary = report.get("summary") or {}
    lines = [
        f"history: {report.get('history')}",
        (
            f"files {summary.get('files', 0)}: wrote {summary.get('wrote', 0)}, "
            f"would_write {summary.get('would_write', 0)}, "
            f"unchanged {summary.get('unchanged', 0)}; "
            f"rows restored {summary.get('rows_restored', 0)}"
        ),
    ]
    for row in report.get("results") or []:
        if row.get("restored"):
            lines.append(
                f"  {row.get('ticker')} [{row.get('status')}] restored {row.get('restored')} "
                f"of {row.get('missing_before')} missing rows"
            )
    return "\n".join(lines) + "\n"


STATUSES = (
    "vendor",
    "carried_forward",
    "filled_from_xbrl",
    "new_year_missing",
    "missing_after_history",
    "never_reported",
    "no_statement",
)


def vendor_row_status(payload: Any, *, labels: tuple[str, ...] = CARRY_FORWARD_LABELS) -> str:
    """Classify the latest fiscal year on one financials payload.

    ``vendor`` (a listed row came from the latest fetch), ``carried_forward`` (rows
    present but all carried), ``filled_from_xbrl`` (rows present, none from the
    vendor or carried, at least one from an XBRL filing), ``new_year_missing`` (none on the latest year, which
    first arrived in a refetch without them), ``missing_after_history`` (none on the
    latest year, some on an earlier year), ``never_reported`` (none on any year) or
    ``no_statement``.
    """

    rows = {str(year): row for year, row in _statement(payload).items() if isinstance(row, dict)}
    if not rows:
        return "no_statement"
    latest = max(rows, key=_year_sort)
    carried = _carried_index(payload)
    xbrl = {
        (str(entry.get("year")), str(entry.get("label")))
        for entry in (payload.get(XBRL_FILL_KEY) or [])
        if isinstance(entry, dict)
    }
    present = [label for label in labels if _usable(rows[latest].get(label))]
    vendor_present = [label for label in present if (latest, label) not in xbrl]
    if any((latest, label) not in carried for label in vendor_present):
        return "vendor"
    if vendor_present:
        return "carried_forward"
    if present:
        return "filled_from_xbrl"
    marks = payload.get(NEW_YEAR_MISSING_KEY) if isinstance(payload, dict) else None
    if any(isinstance(m, dict) and str(m.get("year")) == latest for m in marks or []):
        return "new_year_missing"
    earlier = any(
        _usable(row.get(label)) for year, row in rows.items() if year != latest for label in labels
    )
    return "missing_after_history" if earlier else "never_reported"


def summarize_vendor_rows(paths: list[Path]) -> dict[str, Any]:
    counts = dict.fromkeys(STATUSES, 0)
    examples: dict[str, set[str]] = {
        "carried_forward": set(),
        "new_year_missing": set(),
        "missing_after_history": set(),
    }
    for path in paths:
        try:
            payload = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError):
            continue
        status = vendor_row_status(payload)
        counts[status] += 1
        if status in examples:
            examples[status].add(_ticker_from_path(Path(path)))
    return {
        "files": sum(counts.values()),
        "counts": counts,
        "examples": {key: sorted(value) for key, value in examples.items()},
    }


def ops_findings_from_vendor_rows(summary: dict[str, Any]) -> list[dict[str, Any]]:
    """One observe finding. Warn when a newly reported latest year arrived without the rows."""

    counts = summary.get("counts") or {}
    examples = summary.get("examples") or {}
    carried = int(counts.get("carried_forward") or 0)
    new_missing = int(counts.get("new_year_missing") or 0)
    if not carried and not new_missing:
        return []

    def _sample(key: str) -> str:
        names = list(examples.get(key) or [])
        if not names:
            return ""
        more = f" +{len(names) - 8} more" if len(names) > 8 else ""
        return f" ({', '.join(names[:8])}{more})"

    summary_text = (
        f"Of {summary.get('files', 0)} research financials files, the latest fiscal year has "
        f"vendor EPS/share rows on {counts.get('vendor', 0)}, carried-forward rows only on "
        f"{carried}{_sample('carried_forward')}, filled from XBRL filings only on "
        f"{counts.get('filled_from_xbrl', 0)}, and arrived newly reported without them on "
        f"{new_missing}{_sample('new_year_missing')}. Older gaps (latest year without rows "
        f"before this check, earlier years with them): {counts.get('missing_after_history', 0)}; "
        f"never had them: {counts.get('never_reported', 0)}. Yahoo stopped returning "
        "Basic/Diluted EPS and average shares for non-US listings on 2026-12-01; ingest keeps "
        "prior values per fiscal year (carried_forward); a newly reported year is filled from "
        "ESEF/UKSEF filings where tagged (docs/ops/xbrl-annual-eps.md). "
        "Observe-only: no ingest or rememo from this finding. "
        "See docs/ops/vendor-row-carry-forward.md."
    )
    return [
        {
            "severity": "warn" if new_missing else "info",
            "category": "research",
            "title": OPS_TITLE,
            "summary": summary_text,
            "auto_fixable": False,
        }
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Restore Yahoo per-share income rows (Basic/Diluted EPS, Basic/Diluted Average "
            "Shares) on financials_annual.json from the newest git version that had them, "
            "for fiscal years still on the file. Dry-run unless --apply."
        )
    )
    parser.add_argument("--data-dir", type=Path, default=Path("docs/data"))
    parser.add_argument("--repo", type=Path, default=None, help="Git working tree (default: cwd)")
    parser.add_argument(
        "--tickers", action="append", default=None, help="Comma-separated tickers. Repeatable."
    )
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--no-library", action="store_true", help="Skip library market research")
    parser.add_argument("--apply", action="store_true", help="Write files. Default is a dry run.")
    parser.add_argument("--max-versions", type=int, default=BACKFILL_MAX_VERSIONS)
    parser.add_argument("--json", action="store_true", help="Print the report as JSON")
    args = parser.parse_args(argv)
    if args.limit is not None and args.limit < 0:
        sys.stderr.write("--limit must be >= 0\n")
        return 2
    report = run_vendor_rows_backfill(
        data_dir=args.data_dir,
        repo=args.repo or Path.cwd(),
        tickers=_parse_tickers(args.tickers),
        limit=args.limit,
        include_library=not args.no_library,
        apply=args.apply,
        max_versions=args.max_versions,
    )
    if args.json:
        sys.stdout.write(json.dumps(report, indent=2) + "\n")
    else:
        sys.stdout.write(format_backfill_text(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

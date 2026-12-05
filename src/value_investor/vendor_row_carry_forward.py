"""Keep Yahoo annual statement rows when a refetch stops returning them.

Since 2026-12-01 Yahoo omits ``Basic EPS``, ``Diluted EPS``, ``Basic Average
Shares`` and ``Diluted Average Shares`` from annual income statements for
non-US listings, and it can drop any other row at any time. ``ingest_research_sources``
rewrites ``financials_annual.json`` on every fetch, so a dropped row vanished from
the stored file and the operating-decline gate, fair value and share-count readers
lost it.

``carry_forward_vendor_rows`` runs on each rewrite, over every row of the annual
sections (``income_statement``, ``balance_sheet``, ``cash_flow``). For a fiscal
year the new payload has, a row the vendor did not return (absent, null or NaN)
keeps the value the previous file held for that year. A value the vendor did
return is never replaced. A fiscal year only the previous file had is not added
back (Yahoo rolls its oldest column off), and a new fiscal year gets nothing.
When a whole section comes back empty, the fiscal years the fetch's other annual
sections report stand in for it; when every annual section is empty (the fetch
failed), the previous years are kept. Each kept value is listed under the
top-level ``carried_forward`` key with its section, year, label, the ``fetched_at``
of the fetch that returned it, the fetch that first omitted it (``missing_since``)
and reason ``vendor_row_missing``.

Per section and year with carried rows, ``carried_forward_years`` records how many
populated rows the previous file had, how many were carried, labels the vendor
returned that the previous file did not have for that year (``new_vendor_labels``:
a possible rename; no mapping is attempted) and ``bulk_drop`` when more than
``BULK_DROP_SHARE`` of the populated rows went missing at once (likely a vendor
outage). The oldest year of the fetch is exempt from ``bulk_drop``: Yahoo's oldest
column is routinely thin.

``backfill_file`` / the ``ftse-vendor-rows-backfill`` CLI restores the same rows
from the newest git-history version of each file that had them, for fiscal
years the current file still has, and records the source commit.

A fiscal year that first arrives in a refetch is listed under
``fiscal_years_first_fetched``; one that arrives with none of the per-share rows
is also listed under ``per_share_rows_missing_new_years``, so a newly reported
year without EPS is told apart from older gaps.

``vendor_row_status`` and ``check_vendor_per_share_rows`` (ops monitor) report
names whose latest fiscal year has no vendor-returned per-share row, carried rows
by section and label, and (warn) gate-read fields missing on a holding or
buy-tier name's newly reported latest year from every source. XBRL-filled values
(``filled_from_xbrl``, see ``research.xbrl_annual_eps``) are never treated as
vendor rows: callers strip them before carry-forward and the backfill strips them
from each history version first.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from value_investor.quarterly_history_backfill import (
    HISTORY_UNAVAILABLE,
    STATEMENT_NAME,
    _dumps_like,
    _git,
    _git_blob,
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
YEAR_SUMMARY_KEY = "carried_forward_years"
FIRST_FETCHED_KEY = "fiscal_years_first_fetched"
NEW_YEAR_MISSING_KEY = "per_share_rows_missing_new_years"
CARRY_FORWARD_STATEMENT = "income_statement"
ANNUAL_SECTIONS = ("income_statement", "balance_sheet", "cash_flow")
REASON_VENDOR_ROW_MISSING = "vendor_row_missing"

BULK_DROP_SHARE = 0.6
# A year with only a handful of populated rows is Yahoo's thin oldest column, not a drop.
BULK_DROP_MIN_ROWS = 5
NEW_LABELS_KEPT = 10

USABLE_HISTORY = ("available", "shallow")
# Hourly ingest rewrites some files dozens of times a day.
BACKFILL_MAX_VERSIONS = 400

OPS_TITLE = "Vendor per-share rows on latest fiscal year (observe)"
OPS_GATE_FIELDS_TITLE = "Gate fields missing on newly reported fiscal year (holdings / buy tier)"
OPS_STORE_FAILED_TITLE = "Vendor per-share rows check failed"
OPS_TOP_LABELS = 8
OPS_LIST_LIMIT = 10

_SECTION_ORDER = {section: i for i, section in enumerate(ANNUAL_SECTIONS)}
_LABEL_ORDER = {label: i for i, label in enumerate(CARRY_FORWARD_LABELS)}

Key = tuple[str, str, str]


def _usable(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return math.isfinite(float(value))


def _statement(payload: Any, section: str = CARRY_FORWARD_STATEMENT) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {}
    block = payload.get(section)
    return block if isinstance(block, dict) else {}


def _year_sort(year: str) -> int:
    try:
        return int(str(year)[:4])
    except ValueError:
        return 0


def _populated(row: Any) -> set[str]:
    if not isinstance(row, dict):
        return set()
    return {str(label) for label, value in row.items() if _usable(value)}


def _entry_section(row: dict[str, Any]) -> str:
    # Entries written before the carry covered every section have no ``section``.
    return str(row.get("section") or CARRY_FORWARD_STATEMENT).strip()


def _carried_index(payload: Any) -> dict[Key, dict[str, Any]]:
    if not isinstance(payload, dict):
        return {}
    rows = payload.get(CARRY_FORWARD_KEY)
    if not isinstance(rows, list):
        return {}
    index: dict[Key, dict[str, Any]] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        year = str(row.get("year") or "").strip()
        label = str(row.get("label") or "").strip()
        if year and label:
            section = _entry_section(row)
            index[(section, year, label)] = {**row, "section": section}
    return index


def _year_summary_index(payload: Any) -> dict[tuple[str, str], dict[str, Any]]:
    if not isinstance(payload, dict):
        return {}
    out: dict[tuple[str, str], dict[str, Any]] = {}
    for row in payload.get(YEAR_SUMMARY_KEY) or []:
        if isinstance(row, dict) and row.get("year") and row.get("section"):
            out[(str(row["section"]), str(row["year"]))] = row
    return out


def _ordered_entries(entries: dict[Key, dict[str, Any]]) -> list[dict[str, Any]]:
    keys = sorted(
        entries,
        key=lambda key: (
            _SECTION_ORDER.get(key[0], 99),
            -_year_sort(key[1]),
            _LABEL_ORDER.get(key[2], 99),
            key[2],
        ),
    )
    return [entries[key] for key in keys]


def _fetch_years(payload: Any, sections: tuple[str, ...]) -> set[str]:
    return {str(year) for section in sections for year in _statement(payload, section)}


def _target_years(payload: Any, section: str, sections: tuple[str, ...]) -> list[str]:
    """Fiscal years ``section`` covers on ``payload``; other sections stand in when empty."""

    own = [str(year) for year in _statement(payload, section)]
    if own:
        return own
    return sorted(_fetch_years(payload, sections), key=_year_sort)


def _source_entry(
    source: Any,
    source_index: dict[Key, dict[str, Any]],
    key: Key,
    *,
    source_commit: str | None,
    missing_since: Any,
) -> dict[str, Any]:
    prior = source_index.get(key)
    if prior is not None:
        return dict(prior)
    section, year, label = key
    entry: dict[str, Any] = {
        "year": year,
        "label": label,
        "section": section,
        "source_fetched_at": source.get("fetched_at") if isinstance(source, dict) else None,
        "reason": REASON_VENDOR_ROW_MISSING,
    }
    if missing_since:
        entry["missing_since"] = missing_since
    if source_commit:
        entry["source_commit"] = source_commit
    return entry


def _fill_from(
    target: dict[str, Any],
    source: Any,
    *,
    sections: tuple[str, ...] = ANNUAL_SECTIONS,
    labels: tuple[str, ...] | None = None,
    source_commit: str | None = None,
    missing_since: Any = None,
    years_by_section: dict[str, list[str]] | None = None,
) -> list[Key]:
    """Fill missing rows on ``target`` (mutated) from ``source``. Returns filled keys.

    ``years_by_section`` names the fiscal years each section may receive (default:
    the years ``target`` already has, other sections standing in for an empty one).
    """

    entries = _carried_index(target)
    source_index = _carried_index(source)
    filled: list[Key] = []
    for section in sections:
        source_rows = _statement(source, section)
        if not source_rows:
            continue
        years = (
            years_by_section.get(section, [])
            if years_by_section is not None
            else _target_years(target, section, sections)
        )
        target_rows = target.get(section)
        if not isinstance(target_rows, dict):
            target_rows = {}
        for year in years:
            prior_row = source_rows.get(year)
            if not isinstance(prior_row, dict):
                continue
            row = target_rows.get(year)
            row = row if isinstance(row, dict) else {}
            for label, value in prior_row.items():
                label = str(label)
                if labels is not None and label not in labels:
                    continue
                if _usable(row.get(label)) or not _usable(value):
                    continue
                row[label] = value
                key = (section, year, label)
                entries[key] = _source_entry(
                    source,
                    source_index,
                    key,
                    source_commit=source_commit,
                    missing_since=missing_since,
                )
                filled.append(key)
            if row or year in target_rows:
                target_rows[year] = row
        if target_rows or section in target:
            target[section] = target_rows
    if entries:
        target[CARRY_FORWARD_KEY] = _ordered_entries(entries)
    return filled


def carry_forward_vendor_rows(
    existing: Any,
    incoming: Any,
    *,
    labels: tuple[str, ...] | None = None,
    sections: tuple[str, ...] = ANNUAL_SECTIONS,
) -> dict[str, Any]:
    """Return ``incoming`` with annual rows the vendor omitted kept from ``existing``.

    Only fiscal years on ``incoming`` are considered (see the module docstring for an
    empty section or fetch). Vendor values on ``incoming`` always win; a carried
    entry is dropped once the vendor returns that row again. ``labels`` limits the
    carry to named rows (default: every row). A fiscal year the previous file did
    not have is listed under ``FIRST_FETCHED_KEY``, and also under
    ``NEW_YEAR_MISSING_KEY`` while it has none of the per-share rows. Inputs are not
    mutated.
    """

    base = dict(incoming) if isinstance(incoming, dict) else {}
    for key in (CARRY_FORWARD_KEY, YEAR_SUMMARY_KEY, NEW_YEAR_MISSING_KEY, FIRST_FETCHED_KEY):
        base.pop(key, None)
    for section in sections:
        rows = _statement(base, section)
        if rows:
            base[section] = {
                str(year): dict(row) if isinstance(row, dict) else row for year, row in rows.items()
            }

    fetch_years = _fetch_years(base, sections)
    years_by_section: dict[str, list[str]] = {}
    for section in sections:
        if fetch_years:
            years_by_section[section] = _target_years(base, section, sections)
        else:
            years_by_section[section] = [str(year) for year in _statement(existing, section)]

    vendor_rows = {
        section: {year: _populated(_statement(base, section).get(year)) for year in years}
        for section, years in years_by_section.items()
    }
    _fill_from(
        base,
        existing,
        sections=sections,
        labels=labels,
        missing_since=base.get("fetched_at"),
        years_by_section=years_by_section,
    )
    summaries = _year_summaries(
        existing, base, vendor_rows, years_by_section, labels=labels, fetch_years=fetch_years
    )
    if summaries:
        base[YEAR_SUMMARY_KEY] = summaries

    first_fetched = _first_fetched(existing, base, sections)
    if first_fetched:
        base[FIRST_FETCHED_KEY] = first_fetched
    new_years = _new_years_missing(existing, base, labels=CARRY_FORWARD_LABELS)
    if new_years:
        base[NEW_YEAR_MISSING_KEY] = new_years
    return base


def _year_summaries(
    existing: Any,
    merged: dict[str, Any],
    vendor_rows: dict[str, dict[str, set[str]]],
    years_by_section: dict[str, list[str]],
    *,
    labels: tuple[str, ...] | None,
    fetch_years: set[str],
) -> list[dict[str, Any]]:
    """Per section/year with carried rows: drop size, possible renames, bulk-drop flag."""

    entries = _carried_index(merged)
    if not entries:
        return []
    previous_summaries = _year_summary_index(existing)
    oldest = min(fetch_years, key=_year_sort) if fetch_years else None
    summaries: list[dict[str, Any]] = []
    for section, years in years_by_section.items():
        section_missing = not any(vendor_rows[section].values())
        previous_rows = _statement(existing, section)
        for year in years:
            carried = [key for key in entries if key[0] == section and key[1] == year]
            if not carried:
                continue
            populated = _populated(previous_rows.get(year))
            if labels is not None:
                populated &= set(labels)
            vendor = vendor_rows[section].get(year, set())
            prior = previous_summaries.get((section, year)) or {}
            renamed = (vendor - populated) | {
                str(label) for label in prior.get("new_vendor_labels") or [] if label in vendor
            }
            share = len(carried) / max(len(populated), len(carried), 1)
            bulk = (
                len(populated) >= BULK_DROP_MIN_ROWS
                and share > BULK_DROP_SHARE
                and (year != oldest or section_missing)
            )
            summary: dict[str, Any] = {
                "section": section,
                "year": year,
                "previous_rows": max(len(populated), len(carried)),
                "carried": len(carried),
            }
            if year == oldest:
                summary["oldest_year"] = True
            if section_missing:
                summary["section_missing"] = True
            if bulk:
                summary["bulk_drop"] = True
            if renamed:
                summary["new_vendor_labels"] = sorted(renamed)[:NEW_LABELS_KEPT]
            summaries.append(summary)
            for key in carried:
                entry = entries[key]
                entry.pop("bulk_drop", None)
                entry.pop("possible_rename", None)
                if bulk:
                    entry["bulk_drop"] = True
                if renamed:
                    entry["possible_rename"] = True
    if summaries:
        merged[CARRY_FORWARD_KEY] = _ordered_entries(entries)
    summaries.sort(key=lambda s: (_SECTION_ORDER.get(s["section"], 99), -_year_sort(s["year"])))
    return summaries


def _first_fetched(
    existing: Any, merged: dict[str, Any], sections: tuple[str, ...]
) -> list[dict[str, Any]]:
    previous_years = _fetch_years(existing, sections)
    if not previous_years:
        return []
    previous_marks = {
        str(row.get("year")): row
        for row in (existing.get(FIRST_FETCHED_KEY) or [])
        if isinstance(row, dict) and row.get("year")
    }
    marks: list[dict[str, Any]] = []
    for year in _fetch_years(merged, sections):
        if year in previous_marks:
            marks.append(dict(previous_marks[year]))
        elif year not in previous_years:
            marks.append({"year": year, "first_fetched_at": merged.get("fetched_at")})
    return sorted(marks, key=lambda mark: -_year_sort(mark["year"]))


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


def _git_versions(
    repo: Path, relpath: str, *, limit: int, since: str | None = None
) -> list[str] | None:
    args = ["log", "--format=%H", "-n", str(limit)]
    if since:
        args.append(f"--since={since}")
    log = _git(repo, *args, "--", relpath)
    if log.returncode != 0:
        return None
    return [line.strip() for line in log.stdout.splitlines() if line.strip()]


def backfill_file(
    path: Path,
    *,
    repo: Path,
    apply: bool,
    max_versions: int = BACKFILL_MAX_VERSIONS,
    history: str | None = None,
    labels: tuple[str, ...] | None = None,
    sections: tuple[str, ...] = ANNUAL_SECTIONS,
    since: str | None = None,
) -> dict[str, Any]:
    """Restore omitted annual rows on one file from its git history.

    Walks commits newest first (only those since ``since`` when given); each missing
    (section, year, label) takes the value from the newest version that has it, for
    fiscal years the current file still has. Dry-run unless ``apply``. Returns a
    JSON-ready row with restored counts by section.
    """

    resolved = Path(path)
    row: dict[str, Any] = {
        "ticker": _ticker_from_path(resolved),
        "path": str(resolved),
        "status": "unchanged",
        "missing_before": 0,
        "restored": 0,
        "restored_by_section": {},
        "restored_labels": {},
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

    row["missing_before"] = len(_missing_keys(current, CARRY_FORWARD_LABELS))
    relpath = _repo_relpath(repo, resolved)
    versions = _git_versions(repo, relpath, limit=max_versions, since=since) if relpath else None
    if versions is None:
        row["status"] = "history_unavailable"
        row["note"] = HISTORY_UNAVAILABLE
        return row
    row["versions"] = len(versions)

    restored: list[Key] = []
    for rev in versions:
        blob = _git_blob(repo, rev, relpath)
        if blob is None:
            continue
        blob = strip_xbrl_fills(blob)
        restored.extend(
            _fill_from(current, blob, sections=sections, labels=labels, source_commit=rev[:11])
        )
    row["restored"] = len(restored)
    if not restored:
        return row
    row["restored_by_section"] = dict(Counter(key[0] for key in restored))
    row["restored_labels"] = dict(Counter(key[2] for key in restored).most_common())
    row["restored_years"] = sorted({key[1] for key in restored}, key=lambda y: -_year_sort(y))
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
    labels: tuple[str, ...] | None = None,
    since: str | None = None,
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
            labels=labels,
            since=since,
        )
        for path in paths
    ]
    statuses = ("wrote", "would_write", "unchanged", "missing", "unreadable", "history_unavailable")
    summary: dict[str, Any] = {
        status: sum(1 for r in results if r["status"] == status) for status in statuses
    }
    summary["files"] = len(results)
    summary["rows_restored"] = sum(int(r["restored"]) for r in results)
    by_section: Counter[str] = Counter()
    by_label: Counter[str] = Counter()
    for result in results:
        by_section.update(result.get("restored_by_section") or {})
        by_label.update(result.get("restored_labels") or {})
    summary["rows_restored_by_section"] = dict(by_section)
    summary["top_labels_restored"] = dict(by_label.most_common(20))
    return {
        "history": history,
        "apply": bool(apply),
        "since": since,
        "summary": summary,
        "results": results,
    }


def format_backfill_text(report: dict[str, Any]) -> str:
    summary = report.get("summary") or {}
    lines = [
        f"history: {report.get('history')}"
        + (f" (versions since {report['since']})" if report.get("since") else ""),
        (
            f"files {summary.get('files', 0)}: wrote {summary.get('wrote', 0)}, "
            f"would_write {summary.get('would_write', 0)}, "
            f"unchanged {summary.get('unchanged', 0)}; "
            f"rows restored {summary.get('rows_restored', 0)}"
        ),
    ]
    by_section = summary.get("rows_restored_by_section") or {}
    if by_section:
        lines.append(
            "by section: " + ", ".join(f"{name} {count}" for name, count in by_section.items())
        )
    for row in report.get("results") or []:
        if row.get("restored"):
            sections = ", ".join(
                f"{name} {count}" for name, count in (row.get("restored_by_section") or {}).items()
            )
            lines.append(
                f"  {row.get('ticker')} [{row.get('status')}] restored {row.get('restored')} "
                f"rows ({sections}); years {', '.join(row.get('restored_years') or [])}"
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
    carried = {
        (year, label)
        for section, year, label in _carried_index(payload)
        if section == CARRY_FORWARD_STATEMENT
    }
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
    by_section: Counter[str] = Counter()
    by_label: Counter[str] = Counter()
    oldest_year_rows = 0
    carried_files: set[str] = set()
    bulk_drops: set[str] = set()
    renames: set[str] = set()
    for path in paths:
        try:
            payload = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError):
            continue
        ticker = _ticker_from_path(Path(path))
        status = vendor_row_status(payload)
        counts[status] += 1
        if status in examples:
            examples[status].add(ticker)
        entries = _carried_index(payload)
        if entries:
            carried_files.add(ticker)
        for section, _year, label in entries:
            by_section[section] += 1
            by_label[f"{section}:{label}"] += 1
        for summary in (payload.get(YEAR_SUMMARY_KEY) or []) if isinstance(payload, dict) else []:
            if not isinstance(summary, dict):
                continue
            tag = f"{ticker} {summary.get('section')} FY{summary.get('year')}"
            if summary.get("oldest_year"):
                oldest_year_rows += int(summary.get("carried") or 0)
            if summary.get("bulk_drop"):
                bulk_drops.add(tag)
            if summary.get("new_vendor_labels"):
                renames.add(tag)
    return {
        "files": sum(counts.values()),
        "counts": counts,
        "examples": {key: sorted(value) for key, value in examples.items()},
        "carried_rows": sum(by_section.values()),
        "carried_files": len(carried_files),
        "carried_by_section": dict(by_section),
        "top_carried_labels": dict(by_label.most_common(OPS_TOP_LABELS)),
        "oldest_year_carried_rows": oldest_year_rows,
        "bulk_drop_years": sorted(bulk_drops),
        "possible_rename_years": sorted(renames),
    }


def gate_field_groups() -> dict[str, tuple[str, ...]]:
    """Annual statement labels the gates and scorers read, grouped by field.

    Built from the readers' own label constants so a new alias there is picked up
    here. A field is present when any of its labels has a value in any annual section.
    """

    from value_investor import financials, ftse_pound_cap, operating_decline_gate
    from value_investor import strategy_book_fair_value as fair_value
    from value_investor.scoring import fcf

    aliases = financials._LABEL_ALIASES
    odg = operating_decline_gate
    groups: dict[str, tuple[str, ...]] = {
        "eps": (*odg.EPS_LABELS, *fcf._BASIC_EPS_LABELS, *fcf._DILUTED_EPS_LABELS),
        "average_shares": tuple(fair_value.SHARE_LABELS),
        "revenue": (*odg.REVENUE_LABELS, *fcf._REVENUE_LABELS, *aliases["total_revenue"]),
        "operating_income": (*odg.OPERATING_INCOME_LABELS, *aliases["operating_income"]),
        "net_income": tuple(aliases["net_income"]),
        "free_cash_flow": (odg.FCF_LABEL, *fcf._FREE_CASHFLOW_LABELS),
        "operating_cash_flow": (
            odg.OPERATING_CASHFLOW_LABEL,
            *fcf._OPERATING_CASHFLOW_LABELS,
            *aliases["operating_cashflow"],
        ),
        "capex": (odg.CAPEX_LABEL, *fcf._CAPEX_LABELS),
        "shares_outstanding": (*ftse_pound_cap._SHARE_FIELDS, *aliases["shares_outstanding"]),
    }
    return {name: tuple(dict.fromkeys(labels)) for name, labels in groups.items()}


def _year_fields(payload: Any, year: str, groups: dict[str, tuple[str, ...]]) -> set[str]:
    present: set[str] = set()
    for section in ANNUAL_SECTIONS:
        populated = _populated(_statement(payload, section).get(year))
        present.update(name for name, labels in groups.items() if populated & set(labels))
    return present


def gate_fields_missing(
    payload: Any, *, groups: dict[str, tuple[str, ...]] | None = None
) -> dict[str, Any] | None:
    """Gate fields absent on a newly reported latest fiscal year but present the year before.

    "Newly reported" means the year is listed under ``FIRST_FETCHED_KEY`` or
    ``NEW_YEAR_MISSING_KEY`` (it arrived in a refetch). Values carried forward or filled
    from XBRL count as present, so a field is listed only when no source has it.
    Returns None when nothing is missing.
    """

    if not isinstance(payload, dict):
        return None
    groups = groups or gate_field_groups()
    rows = _statement(payload)
    years = sorted(
        (str(y) for y, row in rows.items() if _populated(row)), key=_year_sort, reverse=True
    )
    if len(years) < 2:
        return None
    latest, prior = years[0], years[1]
    marks = {
        str(m.get("year")): m
        for key in (NEW_YEAR_MISSING_KEY, FIRST_FETCHED_KEY)
        for m in (payload.get(key) or [])
        if isinstance(m, dict) and m.get("year")
    }
    if latest not in marks:
        return None
    missing = sorted(_year_fields(payload, prior, groups) - _year_fields(payload, latest, groups))
    if not missing:
        return None
    return {
        "latest_year": latest,
        "first_fetched_at": marks[latest].get("first_fetched_at"),
        "missing": missing,
    }


def summarize_gate_fields(targets: list[Any]) -> dict[str, Any]:
    """Gate-field gaps on holdings / buy-tier targets (``EpsTarget``-like objects)."""

    from value_investor.quarterly_history_backfill import load_financials_dict

    groups = gate_field_groups()
    rows: list[dict[str, Any]] = []
    for target in targets:
        payload = load_financials_dict(Path(target.sources_dir) / STATEMENT_NAME)
        if not payload:
            continue
        gap = gate_fields_missing(payload, groups=groups)
        if gap:
            rows.append(
                {"ticker": target.ticker, "market_id": target.market_id, "tier": target.tier, **gap}
            )
    return {"names": len(targets), "missing": rows}


def ops_findings_from_vendor_rows(
    summary: dict[str, Any], gate_summary: dict[str, Any] | None = None
) -> list[dict[str, Any]]:
    """Vendor carry-forward observe finding, plus a warn for gate fields on new years."""

    findings: list[dict[str, Any]] = []
    counts = summary.get("counts") or {}
    examples = summary.get("examples") or {}
    carried = int(counts.get("carried_forward") or 0)
    new_missing = int(counts.get("new_year_missing") or 0)
    carried_rows = int(summary.get("carried_rows") or 0)

    def _sample(names: list[str], limit: int = 8) -> str:
        if not names:
            return ""
        more = f" +{len(names) - limit} more" if len(names) > limit else ""
        return f" ({', '.join(names[:limit])}{more})"

    if carried or new_missing or carried_rows:
        by_section = summary.get("carried_by_section") or {}
        top = summary.get("top_carried_labels") or {}
        bulk = list(summary.get("bulk_drop_years") or [])
        renames = list(summary.get("possible_rename_years") or [])
        summary_text = (
            f"Of {summary.get('files', 0)} research financials files, the latest fiscal year "
            f"has vendor EPS/share rows on {counts.get('vendor', 0)}, carried-forward rows only "
            f"on {carried}{_sample(examples.get('carried_forward') or [])}, filled from XBRL "
            f"filings only on {counts.get('filled_from_xbrl', 0)}, and arrived newly reported "
            f"without them on {new_missing}{_sample(examples.get('new_year_missing') or [])}. "
            f"Older gaps (latest year without rows before this check, earlier years with them): "
            f"{counts.get('missing_after_history', 0)}; never had them: "
            f"{counts.get('never_reported', 0)}. Carried-forward annual rows (any field): "
            f"{carried_rows} on {summary.get('carried_files', 0)} files ("
            + ", ".join(f"{name} {count}" for name, count in by_section.items())
            + f"; oldest fetched year {summary.get('oldest_year_carried_rows', 0)})"
            + (
                "; top labels: " + ", ".join(f"{label} {n}" for label, n in top.items())
                if top
                else ""
            )
            + f". Bulk drops (>{int(BULK_DROP_SHARE * 100)}% of a year's rows at once, likely "
            f"vendor outage): {len(bulk)}{_sample(bulk, 5)}. Years where the vendor returned "
            f"new labels while others went missing (possible rename, old label kept): "
            f"{len(renames)}{_sample(renames, 5)}. Ingest keeps prior values per fiscal year "
            "for every annual row the vendor drops (carried_forward); a newly reported year "
            "is filled from ESEF/UKSEF filings where tagged (docs/ops/xbrl-annual-eps.md). "
            "Observe-only: no ingest or rememo from this finding. "
            "See docs/ops/vendor-row-carry-forward.md."
        )
        findings.append(
            {
                "severity": "warn" if new_missing else "info",
                "category": "research",
                "title": OPS_TITLE,
                "summary": summary_text,
                "auto_fixable": False,
            }
        )

    gaps = list((gate_summary or {}).get("missing") or [])
    if gaps:
        listed = ", ".join(
            f"{row['ticker']} FY{row['latest_year']} ({row['tier']}: {', '.join(row['missing'])})"
            for row in gaps[:OPS_LIST_LIMIT]
        )
        more = len(gaps) - OPS_LIST_LIMIT
        findings.append(
            {
                "severity": "warn",
                "category": "research",
                "title": OPS_GATE_FIELDS_TITLE,
                "summary": (
                    f"{len(gaps)} of {gate_summary.get('names', 0)} holding / buy-tier names "
                    "have a newly reported latest fiscal year missing a field the gates read "
                    f"(present the year before) from vendor, carry-forward and XBRL: {listed}"
                    + (f" and {more} more" if more > 0 else "")
                    + ". The operating-decline gate, fair value and scoring read the field as "
                    "missing (fail closed). Check the filing and the next refetch; no rememo or "
                    "ingest from this finding. See docs/ops/vendor-row-carry-forward.md."
                ),
                "auto_fixable": False,
            }
        )
    return findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Restore annual statement rows (income statement, balance sheet, cash flow) on "
            "financials_annual.json from the newest git version that had them, for fiscal "
            "years still on the file. Dry-run unless --apply."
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
    parser.add_argument(
        "--since",
        default=None,
        help="Only read git versions committed on or after this date (e.g. 2026-11-25)",
    )
    parser.add_argument(
        "--per-share-only",
        action="store_true",
        help="Restore only Basic/Diluted EPS and Basic/Diluted Average Shares",
    )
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
        labels=CARRY_FORWARD_LABELS if args.per_share_only else None,
        since=args.since,
    )
    if args.json:
        sys.stdout.write(json.dumps(report, indent=2) + "\n")
    else:
        sys.stdout.write(format_backfill_text(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

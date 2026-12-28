"""Merge filing and vendor supplements into ``income_statement`` for decline inputs.

Yahoo annual frames often ship a new fiscal year with EPS only (no revenue), skip
FY+1 in the year axis (ASX), or omit quarterlies entirely. The operating-decline
gate reads ``financials_annual.json`` → ``income_statement`` only. This module
enriches that series from data already on the same file (CH year-in-numbers,
operating-revenue aliases) and prunes orphan latest years that break YoY pairs.
Inputs only — no gate rule changes.
"""

from __future__ import annotations

import json
import math
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from value_investor.operating_decline_gate import REVENUE_LABELS
from value_investor.storage import read_json, resolve_json_path, write_json

MERGE_KEY = "annual_income_merged"
OPS_TITLE = "Annual income gaps for operating-decline (P1)"
OPS_FAILED_TITLE = "Annual income gap check failed"

_REVENUE_PRIORITY = ("Total Revenue", "Operating Revenue", "Revenue")


def _usable(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return math.isfinite(float(value))


def _revenue_on_row(row: dict[str, Any]) -> float | None:
    for label in _REVENUE_PRIORITY:
        value = row.get(label)
        if _usable(value):
            return float(value)
    for label in REVENUE_LABELS:
        value = row.get(label)
        if _usable(value):
            return float(value)
    return None


def _set_revenue(row: dict[str, Any], amount: float, *, source_label: str) -> None:
    if _revenue_on_row(row) is not None:
        return
    row["Total Revenue"] = amount
    row.setdefault(f"{MERGE_KEY}_revenue_label", source_label)


def _income(financials: dict[str, Any]) -> dict[str, dict[str, Any]]:
    block = financials.get("income_statement")
    if not isinstance(block, dict):
        block = {}
    return {str(year): dict(row) if isinstance(row, dict) else {} for year, row in block.items()}


def _alias_operating_revenue(
    income: dict[str, dict[str, Any]], fills: list[dict[str, Any]]
) -> None:
    for year, row in income.items():
        if _revenue_on_row(row) is not None:
            continue
        op = row.get("Operating Revenue")
        if _usable(op):
            _set_revenue(row, float(op), source_label="operating_revenue_alias")
            fills.append({"year": year, "source": "operating_revenue_alias"})


def _normalize_quarterly_label(label: str) -> str:
    """Map Yahoo camelCase quarterly rows to annual ``income_statement`` labels."""
    if not label:
        return label
    if " " in label:
        return label
    aliases = {
        "TotalRevenue": "Total Revenue",
        "OperatingRevenue": "Operating Revenue",
        "DilutedEPS": "Diluted EPS",
        "BasicEPS": "Basic EPS",
        "OperatingIncome": "Operating Income",
        "TotalOperatingIncomeAsReported": "Total Operating Income As Reported",
    }
    return aliases.get(label, label)


def _normalize_quarterly_row(row: dict[str, Any]) -> dict[str, Any]:
    return {_normalize_quarterly_label(str(k)): v for k, v in row.items()}


def _promote_trailing_quarterly_fy(
    financials: dict[str, Any],
    income: dict[str, dict[str, Any]],
    fills: list[dict[str, Any]],
) -> None:
    """When annual FY lags, copy the latest trailing-quarter FY row into ``income_statement``."""
    quarterly = financials.get("quarterly_income")
    if not isinstance(quarterly, dict) or not quarterly:
        return
    revenue_years = sorted(int(y) for y, row in income.items() if _revenue_on_row(row) is not None)
    latest_rev_year = revenue_years[-1] if revenue_years else None
    for period in sorted(quarterly.keys(), reverse=True):
        period_s = str(period).strip()
        try:
            period_end = date.fromisoformat(period_s[:10])
        except ValueError:
            continue
        fy = period_end.year
        if fy > datetime.now(UTC).date().year:
            continue
        raw_row = quarterly.get(period)
        if not isinstance(raw_row, dict):
            continue
        row = _normalize_quarterly_row(raw_row)
        rev = _revenue_on_row(row)
        if rev is None:
            continue
        if latest_rev_year is not None and fy <= latest_rev_year:
            continue
        target = income.setdefault(str(fy), {})
        if _revenue_on_row(target) is not None:
            continue
        for label, value in row.items():
            if label not in target or target.get(label) is None:
                target[label] = value
        if _revenue_on_row(target) is None:
            _set_revenue(target, rev, source_label="quarterly_fy_promote")
        fills.append({"year": str(fy), "source": "quarterly_fy_promote", "period": period_s})
        return


def _merge_ch_year_in_numbers(
    financials: dict[str, Any],
    income: dict[str, dict[str, Any]],
    fills: list[dict[str, Any]],
) -> None:
    embedded = financials.get("ch_annual_year_in_numbers")
    if not isinstance(embedded, dict):
        return
    years = embedded.get("years") or []
    for entry in years:
        if not isinstance(entry, dict):
            continue
        year = str(entry.get("year") or "").strip()
        rev_m = entry.get("revenue_millions")
        if not year or not _usable(rev_m):
            continue
        row = income.setdefault(year, {})
        amount = float(rev_m) * 1_000_000.0
        _set_revenue(row, amount, source_label="ch_annual_year_in_numbers")
        adj = entry.get("adjusted_operating_profit_millions")
        if _usable(adj) and not _usable(row.get("Operating Income")):
            row["Operating Income"] = float(adj) * 1_000_000.0
        fills.append({"year": year, "source": "ch_annual_year_in_numbers"})


def _prune_orphan_latest_revenue_year(
    income: dict[str, dict[str, Any]], fills: list[dict[str, Any]]
) -> None:
    revenue_years = sorted(int(y) for y, row in income.items() if _revenue_on_row(row) is not None)
    if len(revenue_years) < 2:
        return
    latest = revenue_years[-1]
    if latest - 1 in revenue_years:
        return
    prior = revenue_years[-2]
    latest_rev = _revenue_on_row(income[str(latest)]) or 0.0
    prior_rev = _revenue_on_row(income[str(prior)]) or 0.0
    # Drop latest FY revenue when FY-1 is missing (Yahoo TTM / stub year keys).
    _ = prior_rev, latest_rev
    if True:
        income.pop(str(latest), None)
        fills.append({"year": str(latest), "source": "pruned_orphan_revenue_year"})


def merge_supplemental_annual_income_statement(financials: dict[str, Any]) -> dict[str, Any]:
    """Return a copy of ``financials`` with ``income_statement`` enriched for decline gates."""
    if not isinstance(financials, dict):
        return {}
    out = dict(financials)
    income = _income(out)
    if not income:
        return out
    fills: list[dict[str, Any]] = []
    _alias_operating_revenue(income, fills)
    _promote_trailing_quarterly_fy(out, income, fills)
    _merge_ch_year_in_numbers(out, income, fills)
    _prune_orphan_latest_revenue_year(income, fills)
    if fills:
        out["income_statement"] = income
        prior = out.get(MERGE_KEY) or []
        if not isinstance(prior, list):
            prior = []
        out[MERGE_KEY] = prior + fills
    return out


def backfill_annual_income_statement_merge(
    research_root: Path,
    library_root: Path | None,
) -> dict[str, Any]:
    """Apply merge to every library/FTSE ``financials_annual.json``; persist when changed."""
    from value_investor.quarterly_history_backfill import collect_financials_paths

    data_dir = Path(research_root).parent
    paths = collect_financials_paths(
        data_dir,
        include_library=library_root is not None,
    )
    updated: list[str] = []
    errors: list[str] = []
    for path in paths:
        resolved = resolve_json_path(path)
        if resolved is None:
            continue
        try:
            payload = read_json(resolved)
        except (OSError, ValueError, TypeError) as exc:
            errors.append(f"{path}: {exc}")
            continue
        if not isinstance(payload, dict):
            continue
        merged = merge_supplemental_annual_income_statement(payload)
        if merged.get("income_statement") == payload.get("income_statement") and not (
            merged.get(MERGE_KEY) and merged.get(MERGE_KEY) != payload.get(MERGE_KEY)
        ):
            continue
        try:
            write_json(resolved, merged, compact=True, compress=False)
            ticker = path.parent.parent.name
            updated.append(ticker)
        except OSError as exc:
            errors.append(f"{path}: write {exc}")
    return {
        "updated_tickers": updated,
        "updated_count": len(updated),
        "errors": errors[:20],
    }


def _p1_decline_gap_tickers(complete_names_path: Path) -> list[str]:
    payload = read_json(complete_names_path)
    if not isinstance(payload, dict):
        return []
    out: list[str] = []
    for row in payload.get("rows") or []:
        if not isinstance(row, dict) or row.get("complete"):
            continue
        gaps = row.get("gaps") or []
        if "decline_verdict" not in gaps:
            continue
        if int(row.get("p1_tier") or 99) > 2:
            continue
        ticker = str(row.get("ticker") or "").strip().upper()
        if ticker:
            out.append(ticker)
    return out


def summarize_annual_income_decline_gaps(
    *,
    data_dir: Path = Path("docs/data"),
    as_of: datetime | None = None,
) -> dict[str, Any]:
    """Tickers whose annual revenue still fails decline ``_latest_pair`` after merge."""

    from value_investor.operating_decline_gate import REVENUE_LABELS as DECLINE_REVENUE_LABELS
    from value_investor.operating_decline_gate import (
        _label_candidates,
        _select_series,
    )

    as_of_date = (as_of or datetime.now(UTC)).date()
    tickers = _p1_decline_gap_tickers(data_dir / "complete_names.json")
    library_root = data_dir / "library"
    research_root = data_dir / "research"
    blocked: list[dict[str, str]] = []
    decidable_after_merge = 0
    for ticker in tickers:
        sources = None
        for base in (library_root / "markets",):
            if not base.is_dir():
                continue
            for market_dir in base.iterdir():
                candidate = market_dir / "screen" / "research" / ticker / "sources"
                if (candidate / "financials_annual.json").is_file():
                    sources = candidate
                    break
            if sources:
                break
        if sources is None:
            candidate = research_root / ticker / "sources"
            if (candidate / "financials_annual.json").is_file():
                sources = candidate
        if sources is None:
            blocked.append({"ticker": ticker, "why": "no_financials_annual"})
            continue
        path = sources / "financials_annual.json"
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            blocked.append({"ticker": ticker, "why": "unreadable_financials"})
            continue
        merged = merge_supplemental_annual_income_statement(raw)
        income = merged.get("income_statement") or {}
        picked = _select_series(
            _label_candidates(income, DECLINE_REVENUE_LABELS, as_of_date), as_of_date
        )
        if picked is not None and picked[1][1] is not None:
            decidable_after_merge += 1
        else:
            blocked.append(
                {
                    "ticker": ticker,
                    "why": "revenue_stale_or_incomplete",
                    "latest_fy": "",
                }
            )
    return {
        "as_of": as_of_date.isoformat(),
        "p1_decline_gap_tickers": tickers,
        "decidable_revenue_after_merge": decidable_after_merge,
        "still_blocked": blocked,
    }


def ops_findings_from_annual_income_gaps(summary: dict[str, Any]) -> list[dict[str, Any]]:
    blocked = summary.get("still_blocked") or []
    total = len(summary.get("p1_decline_gap_tickers") or [])
    decidable = int(summary.get("decidable_revenue_after_merge") or 0)
    if total == 0:
        return []
    examples = ", ".join(f"{row.get('ticker')} ({row.get('why')})" for row in blocked[:8])
    severity = "warn" if blocked else "info"
    return [
        {
            "severity": severity,
            "category": "research",
            "title": OPS_TITLE,
            "summary": (
                f"P1 decline_verdict gaps: {decidable}/{total} have evaluable annual "
                f"revenue YoY after supplemental merge. Still blocked: {examples or 'none'}."
            ),
            "auto_fixable": False,
        }
    ]

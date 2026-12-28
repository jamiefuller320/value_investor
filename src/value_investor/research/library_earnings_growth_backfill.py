"""Backfill ``earnings_growth`` on library screen rows for sector earnings breadth.

Sector headwind (library markets) counts a member toward earnings coverage when the
operating-decline store has a verdict, ``earnings_growth`` is on ``latest_signals.csv``,
or material v0 screen fields are present. This module fills missing
``earnings_growth`` from metrics snapshots and Yahoo ``info.earningsGrowth`` during
ingest refresh — inputs only, no gate rule changes.
"""

from __future__ import annotations

import csv
import math
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from value_investor.library_screen import _metrics_latest_path
from value_investor.storage import read_json, write_json

OPS_TITLE = "Library sector earnings_growth gaps (P1)"
OPS_FAILED_TITLE = "Library earnings_growth backfill failed"


def _finite(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _row_earnings_growth(row: dict[str, Any]) -> float | None:
    return _finite(row.get("earnings_growth"))


def _eps_yoy_from_financials(financials: dict[str, Any], as_of: date | None = None) -> float | None:
    """Annual diluted-EPS YoY from ``financials_annual.json`` (same freshness bar as decline)."""
    from value_investor.operating_decline_gate import EPS_LABELS, _latest_pair, _year_series
    from value_investor.research.annual_income_statement_merge import (
        merge_supplemental_annual_income_statement,
    )

    if not isinstance(financials, dict):
        return None
    merged = merge_supplemental_annual_income_statement(financials)
    income = merged.get("income_statement") or {}
    if not isinstance(income, dict):
        return None
    as_of_date = as_of or datetime.now(UTC).date()
    series: dict[int, float] = {}
    for label in EPS_LABELS:
        series = _year_series(income, label, as_of_date)
        if series:
            break
    pair = _latest_pair(series, as_of_date)
    if pair is None or pair[1] is None:
        return None
    latest, prior, _prior2 = pair
    if prior[1] == 0:
        return None
    return latest[1] / prior[1] - 1.0


def _financials_path(library_root: Path, market_id: str, ticker: str) -> Path:
    return (
        Path(library_root)
        / "markets"
        / market_id
        / "screen"
        / "research"
        / ticker
        / "sources"
        / "financials_annual.json"
    )


def _fetch_yahoo_earnings_growth(ticker: str) -> float | None:
    try:
        import yfinance as yf
    except ImportError:
        return None
    try:
        info = yf.Ticker(str(ticker).strip()).info or {}
    except (OSError, ValueError, TypeError, KeyError):
        return None
    if not isinstance(info, dict):
        return None
    return _finite(info.get("earningsGrowth"))


def backfill_market_earnings_growth(
    library_root: Path,
    market_id: str,
    *,
    tickers: set[str] | None = None,
    fetch_yahoo: bool = True,
    persist: bool = True,
) -> dict[str, Any]:
    """Fill missing ``earnings_growth`` on ``latest_signals.csv`` (and metrics when present)."""
    market = str(market_id or "").strip()
    root = Path(library_root)
    screen_dir = root / "markets" / market / "screen"
    signals_path = screen_dir / "latest_signals.csv"
    if not signals_path.is_file():
        return {"market": market, "skipped": True, "reason": "missing_latest_signals"}

    with signals_path.open(newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        fieldnames = list(reader.fieldnames or [])
        rows = [dict(row) for row in reader]
    if "earnings_growth" not in fieldnames:
        fieldnames.append("earnings_growth")

    metrics_path = _metrics_latest_path(root, market)
    metrics_rows: list[dict[str, Any]] = []
    metrics_by_ticker: dict[str, dict[str, Any]] = {}
    if metrics_path.is_file():
        try:
            loaded = read_json(metrics_path)
            if isinstance(loaded, list):
                metrics_rows = [dict(r) for r in loaded if isinstance(r, dict)]
                for row in metrics_rows:
                    ticker = str(row.get("ticker") or "").strip().upper()
                    if ticker:
                        metrics_by_ticker[ticker] = row
        except (OSError, ValueError, TypeError):
            metrics_rows = []

    updated_signals = 0
    updated_metrics = 0
    yahoo_filled = 0
    metrics_filled = 0
    annual_eps_filled = 0
    as_of_date = datetime.now(UTC).date()
    for row in rows:
        ticker = str(row.get("ticker") or "").strip().upper()
        if not ticker:
            continue
        if tickers is not None and ticker not in tickers:
            continue
        if _row_earnings_growth(row) is not None:
            continue
        metric_row = metrics_by_ticker.get(ticker)
        from_metrics = _row_earnings_growth(metric_row) if metric_row else None
        if from_metrics is not None:
            row["earnings_growth"] = str(from_metrics)
            updated_signals += 1
            metrics_filled += 1
            continue
        fin_path = _financials_path(root, market, ticker)
        if fin_path.is_file():
            try:
                financials = read_json(fin_path)
            except (OSError, ValueError, TypeError):
                financials = None
            if isinstance(financials, dict):
                derived = _eps_yoy_from_financials(financials, as_of_date)
                if derived is not None:
                    row["earnings_growth"] = str(derived)
                    updated_signals += 1
                    annual_eps_filled += 1
                    if metric_row is not None:
                        metric_row["earnings_growth"] = derived
                        updated_metrics += 1
                    continue
        if not fetch_yahoo:
            continue
        fetched = _fetch_yahoo_earnings_growth(ticker)
        if fetched is None:
            continue
        row["earnings_growth"] = str(fetched)
        updated_signals += 1
        yahoo_filled += 1
        if metric_row is not None:
            metric_row["earnings_growth"] = fetched
            updated_metrics += 1

    if persist and updated_signals:
        with signals_path.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(rows)
    if persist and updated_metrics and metrics_rows:
        write_json(metrics_path, metrics_rows, compact=True, compress=metrics_path.suffix == ".gz")

    return {
        "market": market,
        "skipped": False,
        "signals_updated": updated_signals,
        "metrics_updated": updated_metrics,
        "from_metrics": metrics_filled,
        "from_yahoo": yahoo_filled,
        "from_annual_eps": annual_eps_filled,
    }


def backfill_library_earnings_growth(
    library_root: Path,
    markets: list[str],
    *,
    persist: bool = True,
) -> dict[str, Any]:
    """Run ``backfill_market_earnings_growth`` for each market; aggregate counts."""
    results: list[dict[str, Any]] = []
    for market in markets:
        if not str(market).strip():
            continue
        results.append(
            backfill_market_earnings_growth(
                library_root,
                market,
                persist=persist,
            )
        )
    return {
        "markets": results,
        "signals_updated": sum(int(r.get("signals_updated") or 0) for r in results),
        "from_yahoo": sum(int(r.get("from_yahoo") or 0) for r in results),
        "from_metrics": sum(int(r.get("from_metrics") or 0) for r in results),
        "from_annual_eps": sum(int(r.get("from_annual_eps") or 0) for r in results),
    }


def summarize_sector_earnings_growth_gaps(
    *,
    data_dir: Path = Path("docs/data"),
) -> dict[str, Any]:
    """P1 ``sector_verdict`` gap tickers whose markets still lack earnings_growth on screen rows."""
    from value_investor.sector_headwind_gate import (
        MIN_COVERAGE_SHARE,
        MIN_MEMBERS_WITH_DATA,
        _graduated_library_markets,
        _read_signal_rows,
    )

    cn_path = data_dir / "complete_names.json"
    try:
        cn = read_json(cn_path)
    except (OSError, ValueError, TypeError):
        return {"error": "complete_names_unreadable"}
    gap_tickers: list[tuple[str, str]] = []
    for row in cn.get("rows") or []:
        if not isinstance(row, dict) or row.get("complete"):
            continue
        gaps = row.get("gaps") or []
        if "sector_verdict" not in gaps:
            continue
        if int(row.get("p1_tier") or 99) > 2:
            continue
        ticker = str(row.get("ticker") or "").strip().upper()
        market = str(row.get("market") or "").strip()
        if ticker and market:
            gap_tickers.append((market, ticker))

    library_root = data_dir / "library"
    status_path = data_dir / "market_status.json"
    graduated: list[str] = []
    if status_path.is_file():
        try:
            status = read_json(status_path)
            graduated, _ = _graduated_library_markets(status if isinstance(status, dict) else {})
        except (OSError, ValueError, TypeError):
            graduated = []

    missing_on_screen: list[str] = []
    for market, ticker in gap_tickers:
        if market not in graduated:
            continue
        signals = library_root / "markets" / market / "screen" / "latest_signals.csv"
        if not signals.is_file():
            missing_on_screen.append(f"{market}:{ticker}:no_csv")
            continue
        try:
            members = _read_signal_rows(signals)
        except (OSError, UnicodeDecodeError, csv.Error):
            missing_on_screen.append(f"{market}:{ticker}:unreadable_csv")
            continue
        by_ticker = {str(m.get("ticker") or "").strip().upper(): m for m in members}
        row = by_ticker.get(ticker)
        if row is None:
            missing_on_screen.append(f"{market}:{ticker}:not_on_screen")
        elif _row_earnings_growth(row) is None:
            missing_on_screen.append(f"{market}:{ticker}:no_earnings_growth")

    return {
        "p1_sector_gap_tickers": [f"{m}:{t}" for m, t in gap_tickers],
        "missing_earnings_growth_on_screen": missing_on_screen,
        "min_members": MIN_MEMBERS_WITH_DATA,
        "min_coverage_share": MIN_COVERAGE_SHARE,
    }


def ops_findings_from_sector_earnings_gaps(summary: dict[str, Any]) -> list[dict[str, Any]]:
    missing = summary.get("missing_earnings_growth_on_screen") or []
    total = len(summary.get("p1_sector_gap_tickers") or [])
    if total == 0:
        return []
    severity = "warn" if missing else "info"
    examples = ", ".join(str(x) for x in missing[:6])
    return [
        {
            "severity": severity,
            "category": "research",
            "title": OPS_TITLE,
            "summary": (
                f"P1 sector_verdict gaps: {total - len(missing)}/{total} have "
                f"earnings_growth on latest_signals when applicable. "
                f"Still missing: {examples or 'none'}."
            ),
            "auto_fixable": False,
        }
    ]

"""Sector headwind gate member universe for price-chart coverage (strategy part 3).

The gate scores every member on each market screen (FTSE ``latest.json`` reports
and each graduated library ``latest_signals.csv``). Daily close refresh previously
covered buy-tier names and open episodes only; this module selects the wider pool
the gate reads for price breadth and the 126-day trend.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

from value_investor.sector_headwind_gate import (
    DEFAULT_LATEST_PATH,
    DEFAULT_LIBRARY_ROOT,
    DEFAULT_MARKET_STATUS,
    FTSE_MARKET,
    RETURN_LOOKBACK_126D,
    _chart_rows_as_of,
    _graduated_library_markets,
    _latest_close_and_sma,
    _read_json,
    _read_signal_rows,
    _screen_date_from_market,
)

SECTOR_GATE_CHART_REFILL_STATE = "sector_gate_chart_refill.json"


def load_sector_gate_members_by_market(
    *,
    latest_path: Path = DEFAULT_LATEST_PATH,
    market_status_path: Path = DEFAULT_MARKET_STATUS,
    library_root: Path = DEFAULT_LIBRARY_ROOT,
) -> tuple[dict[str, list[dict[str, Any]]], list[dict[str, str]]]:
    """Return the same membership files the sector gate scores.

    Keys are market ids (``ftse350`` plus graduated library markets). Values are
    screen rows with at least ``ticker``; library rows include ``sector`` and
    ``signal`` from CSV. Markets skipped by the gate include a reason in the
    second return value.
    """
    members_by_market: dict[str, list[dict[str, Any]]] = {}
    skipped: list[dict[str, str]] = []

    latest_file = Path(latest_path)
    if latest_file.is_file():
        try:
            latest = _read_json(latest_file)
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            skipped.append({"market": FTSE_MARKET, "reason": "unreadable_latest"})
            latest = {}
        reports = latest.get("reports")
        if isinstance(reports, list):
            ftse_rows = [row for row in reports if isinstance(row, dict) and row.get("ticker")]
            if ftse_rows:
                members_by_market[FTSE_MARKET] = ftse_rows
        else:
            skipped.append({"market": FTSE_MARKET, "reason": "missing_ftse_reports"})
    else:
        skipped.append({"market": FTSE_MARKET, "reason": "missing_latest"})

    status_path = Path(market_status_path)
    if not status_path.is_file():
        skipped.append({"market": "*", "reason": "market_status_missing"})
        return members_by_market, skipped
    try:
        status = _read_json(status_path)
    except (OSError, ValueError, TypeError):
        skipped.append({"market": "*", "reason": "market_status_unreadable"})
        return members_by_market, skipped

    graduated, not_graduated = _graduated_library_markets(
        status if isinstance(status, dict) else {}
    )
    skipped.extend(not_graduated)
    root = Path(library_root)
    for market in dict.fromkeys(graduated):
        market_dir = root / "markets" / market
        signals = market_dir / "screen" / "latest_signals.csv"
        if not signals.is_file():
            skipped.append({"market": market, "reason": "missing_screen"})
            continue
        if _screen_date_from_market(market_dir) is None:
            skipped.append({"market": market, "reason": "missing_screen_date"})
            continue
        try:
            members_by_market[market] = _read_signal_rows(signals)
        except (OSError, UnicodeDecodeError):
            skipped.append({"market": market, "reason": "unreadable_screen"})
    return members_by_market, skipped


def chart_usable_for_sector_gate(
    chart: dict[str, Any] | None,
    as_of: date,
) -> bool:
    """True when the chart can supply both SMA200 breadth and a 126d return."""
    if not isinstance(chart, dict):
        return False
    rows = _chart_rows_as_of(chart, as_of)
    if len(rows) <= RETURN_LOOKBACK_126D:
        return False
    return _latest_close_and_sma(rows) is not None


def sector_pool_reports(
    market_rows: list[dict[str, Any]] | None,
    *,
    buy_reports: dict[str, dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Minimal report dicts for ``ensure_price_charts`` keyed by ticker."""
    reports: dict[str, dict[str, Any]] = dict(buy_reports)
    for row in market_rows or []:
        if not isinstance(row, dict):
            continue
        ticker = str(row.get("ticker") or "").strip()
        if not ticker or ticker in reports:
            continue
        reports[ticker] = {
            "ticker": ticker,
            "name": str(row.get("name") or ticker),
            "signal": str(row.get("signal") or ""),
        }
    return reports

"""Fetch missing ``financials_annual.json`` for sector peers (earnings breadth inputs)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from value_investor.storage import write_json


def _financials_path(library_root: Path, market_id: str, ticker: str) -> Path:
    return (
        library_root
        / "markets"
        / market_id
        / "screen"
        / "research"
        / ticker
        / "sources"
        / "financials_annual.json"
    )


def backfill_sector_peer_financials(
    library_root: Path,
    market_id: str,
    tickers: list[str],
    *,
    max_fetch: int = 20,
    persist: bool = True,
) -> dict[str, Any]:
    """Yahoo annual fetch + income merge for sector members still missing financials."""
    from value_investor.research.annual_income_statement_merge import (
        merge_supplemental_annual_income_statement,
    )
    from value_investor.research.ingest import fetch_annual_financials

    market = str(market_id or "").strip()
    root = Path(library_root)
    fetched: list[str] = []
    skipped: list[str] = []
    errors: list[str] = []
    for ticker in tickers:
        if len(fetched) >= max_fetch:
            break
        token = str(ticker or "").strip().upper()
        if not token:
            continue
        path = _financials_path(root, market, token)
        if path.is_file():
            skipped.append(token)
            continue
        try:
            payload = merge_supplemental_annual_income_statement(fetch_annual_financials(token))
        except (OSError, ValueError, TypeError) as exc:
            errors.append(f"{token}: {exc}")
            continue
        if persist:
            path.parent.mkdir(parents=True, exist_ok=True)
            write_json(path, payload, compact=True, compress=False)
        fetched.append(token)
    return {
        "market": market,
        "fetched": fetched,
        "skipped_existing": len(skipped),
        "errors": errors[:10],
    }


def peer_tickers_for_earnings_thin_sectors(
    market_id: str,
    *,
    gate_store_path: Path = Path("docs/data/sector_headwind_gate.json"),
    library_root: Path = Path("docs/data/library"),
) -> list[str]:
    """Members of own-market sectors blocked on earnings breadth (from the last gate store)."""
    from value_investor.storage import read_json

    market = str(market_id or "").strip()
    try:
        store = read_json(gate_store_path)
    except (OSError, ValueError, TypeError):
        return []
    sectors = store.get("sectors") if isinstance(store.get("sectors"), dict) else {}
    out: list[str] = []
    seen: set[str] = set()
    for key, row in sectors.items():
        if not isinstance(row, dict):
            continue
        if str(row.get("market") or "").strip() != market:
            continue
        if str(key).startswith("region:") or row.get("scope") == "regional":
            continue
        if row.get("verdict") != "insufficient_data":
            continue
        reasons = {
            str(r.get("code") or "") for r in (row.get("reasons") or []) if isinstance(r, dict)
        }
        if "INSUFFICIENT_CORE_COVERAGE" not in reasons:
            continue
        metrics = row.get("metrics") if isinstance(row.get("metrics"), dict) else {}
        share = metrics.get("earnings_coverage_share")
        if share is not None and float(share) >= 0.6:
            continue
        for token in row.get("members") or []:
            ticker = str(token or "").strip().upper()
            if not ticker or ticker in seen:
                continue
            if _financials_path(library_root, market, ticker).is_file():
                continue
            seen.add(ticker)
            out.append(ticker)
    return out

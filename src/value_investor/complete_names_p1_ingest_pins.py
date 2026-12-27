"""P1-order ingest / gap-closure pins from the complete-names scoreboard.

Owner-approved binds on names Investment uses (holdings → signal-day → feeders):
filing bodies, research overlay, FCF basis, then gate fields that ingest can
lift (decline / sector insufficient_data). Inputs and priority only — no gate
rule changes.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

from value_investor.complete_names import (
    DEFAULT_STORE_PATH,
    P1_TIER_FEEDER_REST,
    P1_TIER_HOLDING,
    P1_TIER_SIGNAL_DAY,
    _read,
)
from value_investor.storage import write_json

DEFAULT_PINS_STORE_PATH = Path("docs/data/complete_names_p1_ingest_pins.json")
FINDING_TITLE = "Data pillar P1 complete-names ingest pins"

# Binds cleared via ingest / inventory refresh before rememo spray.
P1_BIND_GAPS_FOR_INGEST: tuple[str, ...] = (
    "filing_bodies",
    "research_overlay",
    "fcf_basis",
    "decline_verdict",
    "sector_verdict",
)

_GAP_RANK = {name: idx for idx, name in enumerate(P1_BIND_GAPS_FOR_INGEST)}


def _gap_sort_key(gaps: list[str]) -> tuple[int, str]:
    ranked = [_GAP_RANK[g] for g in gaps if g in _GAP_RANK]
    if not ranked:
        return (len(P1_BIND_GAPS_FOR_INGEST) + 5, "")
    return (min(ranked), ",".join(sorted(g for g in gaps if g in _GAP_RANK)))


def list_p1_ingest_pin_rows(
    payload: dict[str, Any],
    *,
    market_id: str | None = None,
    max_p1_tier: int = P1_TIER_FEEDER_REST,
) -> list[dict[str, Any]]:
    """Incomplete in-scope rows with ingest-actionable gaps, P1 serve order."""
    wanted = str(market_id or "").strip()
    out: list[dict[str, Any]] = []
    for row in payload.get("rows") or []:
        if not isinstance(row, dict) or row.get("complete"):
            continue
        tier = int(row.get("p1_tier") or P1_TIER_FEEDER_REST)
        if tier > max_p1_tier:
            continue
        gaps = [str(g) for g in row.get("gaps") or [] if str(g) in _GAP_RANK]
        if not gaps:
            continue
        market = str(row.get("market") or "").strip()
        ticker = str(row.get("ticker") or "").strip().upper()
        if not market or not ticker:
            continue
        if wanted and market != wanted:
            continue
        out.append(
            {
                "key": row.get("key") or f"{market}:{ticker}",
                "market": market,
                "ticker": ticker,
                "p1_tier": tier,
                "gaps": gaps,
                "gap_sort": _gap_sort_key(gaps),
            }
        )
    out.sort(key=lambda item: (item["p1_tier"], item["gap_sort"], item["key"]))
    return out


def list_p1_ingest_pin_tickers(
    market_id: str,
    *,
    store_path: Path | None = None,
    max_p1_tier: int = P1_TIER_FEEDER_REST,
) -> list[str]:
    payload = _read(store_path or DEFAULT_STORE_PATH)
    if not payload:
        return []
    seen: set[str] = set()
    tickers: list[str] = []
    for row in list_p1_ingest_pin_rows(payload, market_id=market_id, max_p1_tier=max_p1_tier):
        token = str(row["ticker"])
        if token not in seen:
            seen.add(token)
            tickers.append(token)
    return tickers


def build_p1_ingest_pin_snapshot(
    *,
    store_path: Path = DEFAULT_STORE_PATH,
    as_of: date | None = None,
) -> dict[str, Any]:
    payload = _read(store_path)
    day = as_of or payload.get("as_of")
    rows = list_p1_ingest_pin_rows(payload)
    by_market: dict[str, list[str]] = {}
    for row in rows:
        by_market.setdefault(row["market"], []).append(row["ticker"])
    return {
        "schema_version": 1,
        "as_of": str(day or ""),
        "observe_only": True,
        "influences_live": False,
        "runbook": "docs/ops/complete-names-scoreboard.md",
        "max_p1_tier": P1_TIER_FEEDER_REST,
        "pin_gaps": list(P1_BIND_GAPS_FOR_INGEST),
        "count": len(rows),
        "rows": rows[:200],
        "tickers_by_market": {m: list(dict.fromkeys(ts)) for m, ts in sorted(by_market.items())},
    }


def check_complete_names_p1_ingest_pins(
    *,
    store_path: Path = DEFAULT_STORE_PATH,
    pins_path: Path = DEFAULT_PINS_STORE_PATH,
    as_of: date | None = None,
) -> dict[str, Any]:
    """Persist the pin snapshot and return an ops-monitor finding payload."""
    snapshot = build_p1_ingest_pin_snapshot(store_path=store_path, as_of=as_of)
    write_json(Path(pins_path), snapshot, compact=False)
    holdings = sum(1 for row in snapshot["rows"] if row["p1_tier"] == P1_TIER_HOLDING)
    signal_day = sum(1 for row in snapshot["rows"] if row["p1_tier"] == P1_TIER_SIGNAL_DAY)
    head = snapshot["rows"][:5]
    summary_bits = [
        f"{snapshot['count']} names",
        f"{holdings} open",
        f"{signal_day} signal-day",
    ]
    if head:
        summary_bits.append(
            "head: "
            + ", ".join(f"{r['market']}:{r['ticker']} ({'+'.join(r['gaps'])})" for r in head)
        )
    return {
        "title": FINDING_TITLE,
        "severity": "info",
        "category": "data_pillar",
        "auto_fixable": False,
        "summary": (
            "P1 ingest / gap-closure pin order from the complete-names scoreboard "
            f"({', '.join(summary_bits)}). "
            f"Store: {pins_path.as_posix()}. Pins filing/overlay/FCF binds first; "
            "library ingest and gap-closure merges prepend these tickers."
        ),
    }


__all__ = [
    "DEFAULT_PINS_STORE_PATH",
    "FINDING_TITLE",
    "P1_BIND_GAPS_FOR_INGEST",
    "build_p1_ingest_pin_snapshot",
    "check_complete_names_p1_ingest_pins",
    "list_p1_ingest_pin_rows",
    "list_p1_ingest_pin_tickers",
]

"""Observe-only F9-B binds for Trading 212 catalogue buy-tier names.

Same field meanings as the library inventory (``_row_for_name``): key filing
bodies, the library free-cash-flow divergence check, research overlay
(verdict plus adjusted_signal), and memo presence and age. The memo is still
delivered on demand; this store only records whether one exists and how old
it is.

The rows live in ``docs/data/catalogue_decision_input_inventory.json``. They
are not written into the library inventory and are not read by the strategy
book. Set-aside handoffs are out of scope. Names awaiting a home listing stay
in.

Report-only. Does not rememo, ingest, or change a gate.
"""

from __future__ import annotations

import argparse
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from value_investor.catalogue_universe import (
    catalogue_research_root,
    catalogue_sources_dir,
    describe_handoff,
    iter_catalogue_buy_tier,
    load_catalogue_state,
)
from value_investor.data_library import DEFAULT_LIBRARY_ROOT
from value_investor.decision_input_inventory import BIND_FIELDS, DEFAULT_MEMO_MAX_AGE_DAYS
from value_investor.library_decision_input_inventory import (
    LIBRARY_FCF_DEFINITION,
    _as_utc,
    _gap_counts,
    _number,
    _row_for_name,
)
from value_investor.storage import write_json

DEFAULT_STORE_PATH = Path("docs/data/catalogue_decision_input_inventory.json")
SCHEMA_VERSION = 1
FINDING_TITLE = "Catalogue decision-input binds (observe)"
STORE_FAILED_TITLE = "Catalogue decision-input binds observe failed"

LEARNING_QUESTION = (
    "For every Trading 212 catalogue buy or strong_buy that is not set aside, "
    "are the four F9-B binds true, computed with the same meanings as the "
    "library inventory from the catalogue research folder and its screening "
    "snapshot, and which binds are the gaps?"
)


def _member_from_snapshot(identity: dict[str, Any]) -> dict[str, Any]:
    snapshot = identity.get("snapshot") if isinstance(identity.get("snapshot"), dict) else {}
    return {
        "name": identity.get("name") or "",
        "signal": str(snapshot.get("signal") or identity.get("signal") or ""),
        "free_cashflow": _number(snapshot.get("free_cashflow")),
    }


def build_catalogue_rows(
    *,
    library_root: Path = DEFAULT_LIBRARY_ROOT,
    as_of: datetime | None = None,
    memo_max_age_days: float = DEFAULT_MEMO_MAX_AGE_DAYS,
) -> list[dict[str, Any]]:
    """One library-shaped bind row per in-scope catalogue name."""
    moment = _as_utc(as_of or datetime.now(UTC))
    root = Path(library_root)
    state = load_catalogue_state(root)
    research_root = catalogue_research_root(root)
    from value_investor.catalogue_profiles import (
        apply_home_listing,
        apply_sector_labels,
        load_resolved_home_rows,
        load_sector_labels,
    )

    sector_labels = load_sector_labels()
    home_rows = load_resolved_home_rows(root)
    rows: list[dict[str, Any]] = []
    for handoff in iter_catalogue_buy_tier(state, library_root=root):
        identity = describe_handoff(handoff, library_root=root)
        apply_home_listing(identity, home_rows)
        ticker = str(identity["ticker"] or "")
        if not ticker:
            continue
        apply_sector_labels([identity], sector_labels)
        snapshot = identity.get("snapshot") if isinstance(identity.get("snapshot"), dict) else {}
        screened = identity.get("screen_as_of")
        if isinstance(screened, datetime) and screened > moment:
            screened = None
            snapshot = {}
        row = _row_for_name(
            market_id=str(identity.get("home_market") or ""),
            ticker=ticker,
            member=_member_from_snapshot(identity),
            run_row=snapshot or None,
            run_at=screened,
            run_name="screening_snapshot.json" if snapshot else None,
            signal_as_of=screened,
            signal_source="screening_snapshot" if snapshot else "handoff",
            research_root=research_root,
            as_of=moment,
            memo_max_age_days=memo_max_age_days,
            library_root=root,
        )
        sources = catalogue_sources_dir(root, str(identity.get("yahoo") or ticker))
        row.update(
            {
                "universe": "catalogue",
                "home_market": identity.get("home_market"),
                "home_region": identity.get("home_region"),
                "isin_country": identity.get("isin_country"),
                "venue": identity.get("venue"),
                "t212_ticker": identity.get("t212_ticker"),
                "isin": identity.get("isin"),
                "sector": identity.get("sector"),
                "industry": identity.get("industry"),
                "awaiting_home_listing": bool(identity.get("awaiting_home_listing")),
                "screening_snapshot": str(sources / "screening_snapshot.json"),
            }
        )
        rows.append(row)
    counts: dict[str, int] = {}
    for row in rows:
        ticker = str(row.get("ticker") or "")
        counts[ticker] = counts.get(ticker, 0) + 1
    for row in rows:
        row["shared_research_folder"] = counts.get(str(row.get("ticker") or ""), 0) > 1
    return rows


def run_catalogue_decision_input_inventory(
    *,
    library_root: Path = DEFAULT_LIBRARY_ROOT,
    store_path: Path = DEFAULT_STORE_PATH,
    memo_max_age_days: float = DEFAULT_MEMO_MAX_AGE_DAYS,
    as_of: datetime | None = None,
    persist: bool = True,
) -> dict[str, Any]:
    """Build the catalogue buy-tier bind inventory and optionally persist it."""
    moment = _as_utc(as_of or datetime.now(UTC))
    rows = build_catalogue_rows(
        library_root=library_root,
        as_of=moment,
        memo_max_age_days=memo_max_age_days,
    )
    gap_counts = _gap_counts(rows)
    dominant: str | None = None
    best = 0
    for name in BIND_FIELDS:
        if gap_counts[name] > best:
            best = gap_counts[name]
            dominant = name
    payload: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "generated_at": moment.isoformat(),
        "as_of": moment.isoformat(),
        "observe_only": True,
        "influences_live": False,
        "learning_question": LEARNING_QUESTION,
        "memo_max_age_days": float(memo_max_age_days),
        "fcf_basis_definition": LIBRARY_FCF_DEFINITION,
        "library_root": str(library_root),
        "scope": "catalogue buy or strong_buy handoffs that are not set aside",
        "summary": {
            "buy_tier_names": len(rows),
            "all_four_green": sum(1 for row in rows if row.get("all_four_green")),
            "gap_counts": gap_counts,
            "dominant_gap_field": dominant,
            "awaiting_home_listing": sum(1 for row in rows if row.get("awaiting_home_listing")),
            "shared_research_folder": sum(1 for row in rows if row.get("shared_research_folder")),
        },
        "rows": rows,
    }
    if persist:
        path = Path(store_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        write_json(path, payload, compact=False)
    return payload


def ops_finding_from_catalogue_decision_input_inventory(payload: dict[str, Any]) -> dict[str, Any]:
    """Summary finding. Observe-only: no rememo, ingest, or engineering task."""
    summary = payload.get("summary") or {}
    gap_counts = summary.get("gap_counts") or {}
    parts = [f"{name}={int(gap_counts.get(name) or 0)}" for name in BIND_FIELDS]
    dominant = summary.get("dominant_gap_field")
    dominant_text = f" Largest gap: {dominant}." if dominant else ""
    text = (
        f"Catalogue buy-tier names not set aside: {int(summary.get('buy_tier_names') or 0)}; "
        f"all four binds true: {int(summary.get('all_four_green') or 0)}. "
        f"Gaps: {', '.join(parts)}.{dominant_text} "
        "Separate from the library inventory and from the strategy book. "
        "Observe-only — do not rememo, ingest, or open an engineering task from "
        "this finding. See docs/data/catalogue_decision_input_inventory.json."
    )
    return {
        "severity": "info",
        "category": "research",
        "title": FINDING_TITLE,
        "summary": text,
        "auto_fixable": False,
    }


def main(argv: list[str] | None = None) -> int:
    """Drill-down. The scheduled path is ops-monitor."""
    parser = argparse.ArgumentParser(description="Catalogue buy-tier decision-input binds")
    parser.add_argument("--library-root", type=Path, default=DEFAULT_LIBRARY_ROOT)
    parser.add_argument("--store", type=Path, default=DEFAULT_STORE_PATH)
    parser.add_argument("--no-persist", action="store_true")
    args = parser.parse_args(argv)
    payload = run_catalogue_decision_input_inventory(
        library_root=args.library_root,
        store_path=args.store,
        persist=not args.no_persist,
    )
    summary = payload.get("summary") or {}
    print(
        f"names={summary.get('buy_tier_names')} all_four={summary.get('all_four_green')} "
        f"gaps={summary.get('gap_counts')}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = [
    "DEFAULT_STORE_PATH",
    "FINDING_TITLE",
    "LEARNING_QUESTION",
    "STORE_FAILED_TITLE",
    "build_catalogue_rows",
    "ops_finding_from_catalogue_decision_input_inventory",
    "run_catalogue_decision_input_inventory",
]

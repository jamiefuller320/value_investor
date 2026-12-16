"""Trading 212 catalogue buy-tier scope for the Data pillar.

The catalogue is not a library market and not a strategy-book universe.
Buy and strong_buy handoffs that are not set aside are scored on their own
line. The Trading 212 venue (US, DE, LSE) is the quoted line, not the home
market used by the sector gate.

Home market comes from the ISIN country (issuer), mapped onto a market that
already sits in the sector gate's frozen regions. A country with no single
market in that map is region-only. A missing country is unmapped. The venue
is never used as the market.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from value_investor.buy_tier_flip_lag import _parse_dt
from value_investor.catalogue_explorer import (
    _SAFE,
    BUY_SIGNALS,
    catalogue_awaiting_home_listing,
    catalogue_handoff_set_aside,
    handoff_isin_country,
    state_path,
)
from value_investor.data_library import DEFAULT_LIBRARY_ROOT
from value_investor.storage import read_json
from value_investor.t212_coverage import t212_venue

# ISIN country -> (home market or None, region). None means the country has
# no single market in the sector gate's frozen list, so the name is scored
# on the region only. Countries absent from this table are unmapped.
CATALOGUE_HOME_BY_ISIN: dict[str, tuple[str | None, str]] = {
    "US": ("sp500", "north_america"),
    "CA": ("tsx60", "north_america"),
    "GB": ("ftse350", "uk"),
    "JE": ("ftse350", "uk"),
    "GG": ("ftse350", "uk"),
    "IM": ("ftse350", "uk"),
    "IE": ("iseq20", "europe"),
    "DE": ("dax", "europe"),
    "FR": ("cac40", "europe"),
    "NL": ("aex", "europe"),
    "BE": ("bel20", "europe"),
    "ES": ("ibex35", "europe"),
    "IT": ("ftse_mib", "europe"),
    "PT": ("psi20", "europe"),
    "AT": ("atx", "europe"),
    "CH": ("smi", "europe"),
    "SE": ("omxs30", "europe"),
    "DK": (None, "europe"),
    "FI": (None, "europe"),
    "NO": (None, "europe"),
    "LU": (None, "europe"),
    "LI": (None, "europe"),
    "AU": ("asx200", "asia_pacific"),
    "HK": ("hang_seng", "asia_pacific"),
    "SG": ("sti", "asia_pacific"),
    "JP": (None, "asia_pacific"),
    "CN": (None, "asia_pacific"),
    "KR": (None, "asia_pacific"),
    "IN": (None, "asia_pacific"),
    "TW": (None, "asia_pacific"),
    "NZ": (None, "asia_pacific"),
}

CATALOGUE_MARKET = "catalogue"


def catalogue_home_market(country: str | None) -> tuple[str | None, str | None]:
    """Return ``(home_market, region)`` for an ISIN country.

    A mapped market's region matches ``REGION_BY_MARKET``. The Trading 212
    venue is not an input.
    """
    code = str(country or "").strip().upper()
    if not code or code not in CATALOGUE_HOME_BY_ISIN:
        return None, None
    market, region = CATALOGUE_HOME_BY_ISIN[code]
    if market is not None:
        from value_investor.sector_headwind_gate import REGION_BY_MARKET

        if REGION_BY_MARKET.get(market) != region:
            raise ValueError(f"catalogue home market {market} is not in region {region}")
    return market, region


def catalogue_research_root(library_root: Path | None = None) -> Path:
    root = Path(library_root) if library_root is not None else DEFAULT_LIBRARY_ROOT
    return root / "catalogue_explorer" / "research"


def catalogue_folder_name(yahoo: str) -> str:
    """Folder name under ``catalogue_explorer/research``, same rule as the explorer."""
    return _SAFE.sub("_", str(yahoo or "").strip())


def catalogue_sources_dir(library_root: Path, yahoo: str) -> Path:
    return catalogue_research_root(library_root) / catalogue_folder_name(yahoo) / "sources"


def load_catalogue_state(library_root: Path | None = None) -> dict[str, Any]:
    path = state_path(library_root)
    if not path.is_file():
        return {}
    try:
        payload = read_json(path)
    except (OSError, ValueError, TypeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def load_screening_snapshot(sources_dir: Path) -> dict[str, Any]:
    path = Path(sources_dir) / "screening_snapshot.json"
    if not path.is_file():
        return {}
    try:
        payload = read_json(path)
    except (OSError, ValueError, TypeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def screen_as_of(handoff: dict[str, Any]) -> datetime | None:
    """When the one-time screen was queued, else when the handoff finished."""
    return _parse_dt(handoff.get("queued_at")) or _parse_dt(handoff.get("finished_at"))


def iter_catalogue_buy_tier(
    state: dict[str, Any] | None,
    *,
    library_root: Path | None = None,
) -> list[dict[str, Any]]:
    """Buy and strong_buy handoffs that are not set aside.

    Names awaiting a home listing stay in scope. Set-aside names do not.
    """
    payload = state if isinstance(state, dict) else {}
    out: list[dict[str, Any]] = []
    for row in payload.get("handoffs") or []:
        if not isinstance(row, dict):
            continue
        signal = str(row.get("signal") or "").strip()
        if signal not in BUY_SIGNALS:
            continue
        if catalogue_handoff_set_aside(row):
            continue
        out.append(row)
    out.sort(
        key=lambda row: catalogue_folder_name(str(row.get("yahoo") or row.get("t212_ticker") or ""))
    )
    return out


def describe_handoff(
    row: dict[str, Any],
    *,
    library_root: Path | None = None,
) -> dict[str, Any]:
    """Identity fields for one in-scope handoff. Does not score binds."""
    yahoo = str(row.get("yahoo") or "").strip()
    folder = catalogue_folder_name(yahoo or str(row.get("t212_ticker") or ""))
    country = handoff_isin_country(row, library_root)
    home_market, region = catalogue_home_market(country)
    snapshot = {}
    if library_root is not None and folder:
        snapshot = load_screening_snapshot(catalogue_sources_dir(library_root, yahoo or folder))
    sector = str(snapshot.get("sector") or row.get("sector") or "").strip() or None
    screened = screen_as_of(row)
    return {
        "ticker": folder,
        "yahoo": yahoo or folder,
        "t212_ticker": str(row.get("t212_ticker") or ""),
        "name": str(row.get("name") or yahoo or folder),
        "signal": str(row.get("signal") or ""),
        "isin": str(row.get("isin") or "") or None,
        "isin_country": country,
        "venue": t212_venue(str(row.get("t212_ticker") or "")),
        "home_market": home_market,
        "home_region": region,
        "sector": sector,
        "awaiting_home_listing": catalogue_awaiting_home_listing(row, library_root=library_root),
        "screen_as_of": screened,
        "snapshot": snapshot,
    }


__all__ = [
    "CATALOGUE_HOME_BY_ISIN",
    "CATALOGUE_MARKET",
    "catalogue_folder_name",
    "catalogue_home_market",
    "catalogue_research_root",
    "catalogue_sources_dir",
    "describe_handoff",
    "iter_catalogue_buy_tier",
    "load_catalogue_state",
    "load_screening_snapshot",
    "screen_as_of",
]

"""Sector classification overrides for peer-relative scoring."""

from __future__ import annotations

import pandas as pd

# Yahoo often labels palm-oil and plantation operators as Consumer Defensive (FMCG).
# Remap them to a commodity/agriculture bucket so sector-relative scores are not
# inflated against stable consumer peers.
AGRICULTURE_COMMODITIES_SECTOR = "Agriculture/Commodities"

TICKER_SECTOR_OVERRIDES: dict[str, str] = {
    "AEP.L": AGRICULTURE_COMMODITIES_SECTOR,
}

MISCLASSIFIED_DEFENSIVE_SECTORS = frozenset({"Consumer Defensive"})

PLANTATION_NAME_FRAGMENTS = (
    "plantation",
    "plantations",
    "palm oil",
    "palm-oil",
    "agricultural",
)


def classification_sector_for_row(
    sector: object | None, source_sector: object | None = None
) -> str | None:
    """Raw sector label before scoring remap (Yahoo/source), when available."""
    source = _scoring_field_text(source_sector)
    if source:
        return source
    normalized = _scoring_field_text(sector)
    return normalized or None


def _scoring_field_text(value: object | None) -> str:
    """Coerce pandas/NaN-safe text from screen rows (sector/name may be float)."""
    if value is None:
        return ""
    try:
        if pd.isna(value):
            return ""
    except (TypeError, ValueError):
        pass
    text = str(value).strip()
    if not text or text.lower() == "nan":
        return ""
    return text


def resolve_scoring_sector(
    ticker: str | None,
    sector: str | None,
    name: str | None = None,
) -> str | None:
    """Return the sector label used for peer-relative scoring."""
    if ticker:
        override = TICKER_SECTOR_OVERRIDES.get(str(ticker).upper())
        if override:
            return override

    sector_norm = _scoring_field_text(sector)
    if sector_norm in MISCLASSIFIED_DEFENSIVE_SECTORS:
        name_l = _scoring_field_text(name).lower()
        if any(fragment in name_l for fragment in PLANTATION_NAME_FRAGMENTS):
            return AGRICULTURE_COMMODITIES_SECTOR

    return sector_norm or None


def apply_sector_overrides(universe: pd.DataFrame) -> pd.DataFrame:
    """Rewrite ``sector`` for issuers that need a scoring peer group override."""
    if universe.empty or "ticker" not in universe.columns:
        return universe

    out = universe.copy()
    new_sectors: list[str | None] = []
    source_sectors: list[str | None] = []
    for row in out.to_dict(orient="records"):
        raw_sector = classification_sector_for_row(row.get("sector"), row.get("source_sector"))
        resolved = resolve_scoring_sector(row.get("ticker"), row.get("sector"), row.get("name"))
        if raw_sector and resolved and raw_sector != resolved:
            source_sectors.append(raw_sector)
        else:
            prior = _scoring_field_text(row.get("source_sector")) or None
            source_sectors.append(prior)
        new_sectors.append(resolved)

    out["sector"] = new_sectors
    if any(s for s in source_sectors):
        out["source_sector"] = source_sectors
    return out

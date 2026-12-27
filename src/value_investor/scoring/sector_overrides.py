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


def classification_source_sector_for_row(
    ticker: object | None,
    sector: object | None,
    name: object | None = None,
    source_sector: object | None = None,
) -> str | None:
    """Pre-remap Yahoo sector for exports when ``sector`` is already the scoring bucket."""
    stored = _scoring_field_text(source_sector)
    sector_norm = _scoring_field_text(sector)
    name_text = _scoring_field_text(name) or None
    scoring = resolve_scoring_sector(
        str(ticker) if ticker is not None else None,
        sector_norm or None,
        name_text,
    )
    if stored and scoring and stored != scoring:
        return stored
    if sector_norm and scoring and scoring != sector_norm:
        return sector_norm
    if scoring == AGRICULTURE_COMMODITIES_SECTOR and sector_norm == AGRICULTURE_COMMODITIES_SECTOR:
        ticker_key = str(ticker).upper() if ticker is not None else ""
        if ticker_key in TICKER_SECTOR_OVERRIDES:
            return "Consumer Defensive"
        name_l = _scoring_field_text(name).lower()
        if name_l and any(fragment in name_l for fragment in PLANTATION_NAME_FRAGMENTS):
            if (
                resolve_scoring_sector(ticker_key or None, "Consumer Defensive", name_text)
                == AGRICULTURE_COMMODITIES_SECTOR
            ):
                return "Consumer Defensive"
    return stored or sector_norm or None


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

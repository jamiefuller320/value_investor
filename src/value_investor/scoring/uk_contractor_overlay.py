"""UK-listed contractor overlays — public-capex cyclicality and revenue/FCF quality warnings."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pandas as pd

from value_investor.scoring.fcf import (
    _filings_index_candidates,
    compute_yoy_growth_rate,
    load_cached_financials,
    load_filing_bodies_for_ticker,
    resolve_free_cashflow,
    screen_ttm_from_row,
)
from value_investor.scoring.interim_quality_overlay import quality_family_passed
from value_investor.storage import read_json, resolve_json_path

_RESEARCH_ROOTS = (
    Path("docs/data/research"),
    Path("docs/data/library/markets/ftse100/screen/research"),
    Path("docs/data/library/markets/ftse250/screen/research"),
)

_REVENUE_LABELS = (
    "Total Revenue",
    "Operating Revenue",
    "Revenue",
)

REVENUE_DECLINE_THRESHOLD = 0.03
FCF_RISE_THRESHOLD = 0.03
FRAMEWORK_BACKLOG_GROWTH_FLOOR = 0.0
SECURED_WORKLOAD_TO_REVENUE_THRESHOLD = 2.0

UK_CONTRACTOR_NAME_FRAGMENTS = (
    "construction",
    "contractor",
    "civil engineering",
    "infrastructure group",
    "building group",
    "fit out",
    "fit-out",
    "costain",
    "balfour",
    "kier",
    "morgan sindall",
    "galliford",
    "interserve",
)

PUBLIC_CAPEX_KEYWORD_FRAGMENTS = (
    "spending review",
    "national highways",
    "regulated water",
    "amp7",
    "amp8",
    "framework agreement",
    "public sector",
    "public infrastructure",
    "infrastructure investment",
    "nuclear new build",
    "hs2",
    "transport for london",
    "tfl",
    "national grid",
)

_MIX_NOTES_FRAGMENTS = (
    "mix of work",
    "segment mix",
    "consultancy",
    "completion of contracts",
    "revenue from contracts which are partially",
    "preferred bidder",
    "forward work",
    "unsatisfied performance obligations",
)

_PUBLIC_CAPEX_RES = tuple(
    re.compile(re.escape(fragment), re.IGNORECASE) for fragment in PUBLIC_CAPEX_KEYWORD_FRAGMENTS
)
_MIX_NOTES_RES = tuple(
    re.compile(re.escape(fragment), re.IGNORECASE) for fragment in _MIX_NOTES_FRAGMENTS
)


def _as_text(value: object | None) -> str:
    """Coerce overlay text fields; pandas NaN floats are truthy and break ``.lower()``."""
    if value is None:
        return ""
    try:
        if pd.isna(value):
            return ""
    except (TypeError, ValueError):
        pass
    text = str(value).strip()
    return "" if text.lower() == "nan" else text


def free_cashflow_for_uk_contractor_overlay(row: pd.Series) -> float | None:
    """Screen TTM FCF for contractor revenue/FCF divergence; prefer harmonised screen TTM."""
    trailing = screen_ttm_from_row(row)
    if trailing is not None:
        return trailing
    return resolve_free_cashflow(row)


def is_uk_listed_contractor(
    ticker: str | None,
    name: str | None,
    sector: str | None = None,
) -> bool:
    """True for LSE contractors where sector overlays should apply."""
    if not ticker or not str(ticker).strip().upper().endswith(".L"):
        return False
    name_l = _as_text(name).lower()
    if any(fragment in name_l for fragment in UK_CONTRACTOR_NAME_FRAGMENTS):
        return True
    sector_l = _as_text(sector).lower()
    if "industrial" in sector_l and "infrastructure" in name_l:
        return True
    return False


def public_capex_exposure_detected(text: str) -> bool:
    if not text:
        return False
    return any(pattern.search(text) for pattern in _PUBLIC_CAPEX_RES)


def public_capex_exposure_for_ticker(
    ticker: str,
    *,
    output_dir: Path | None = None,
) -> bool:
    bodies = load_filing_bodies_for_ticker(ticker, output_dir=output_dir)
    return any(public_capex_exposure_detected(body) for body in bodies)


def filing_mix_notes_confirm(text: str) -> bool:
    """Filing prose explains revenue/FCF divergence (mix, completion, forward-work definitions)."""
    if not text:
        return False
    return any(pattern.search(text) for pattern in _MIX_NOTES_RES)


def filing_mix_notes_for_ticker(
    ticker: str,
    *,
    output_dir: Path | None = None,
) -> bool:
    bodies = load_filing_bodies_for_ticker(ticker, output_dir=output_dir)
    return any(filing_mix_notes_confirm(body) for body in bodies)


def _annual_label_value(year_rows: dict[str, Any], labels: tuple[str, ...]) -> float | None:
    for label in labels:
        value = year_rows.get(label)
        if value is None:
            continue
        try:
            return float(value)
        except (TypeError, ValueError):
            continue
    return None


def extract_filing_revenue_growth_pct(
    financials: dict[str, Any] | None,
) -> float | None:
    income_statement = (financials or {}).get("income_statement") or {}
    if not income_statement:
        return None
    years = sorted((str(year) for year in income_statement.keys()), reverse=True)
    if len(years) < 2:
        return None
    latest = _annual_label_value(income_statement.get(years[0]) or {}, _REVENUE_LABELS)
    prior = _annual_label_value(income_statement.get(years[1]) or {}, _REVENUE_LABELS)
    return compute_yoy_growth_rate(latest, prior)


def revenue_fcf_divergence_warning(
    *,
    revenue_growth_pct: float | None,
    free_cashflow: float | None,
    free_cashflow_prev: float | None,
    mix_notes_confirmed: bool,
) -> bool:
    """Falling revenue with rising FCF is a quality warning until mix notes confirm."""
    if mix_notes_confirmed:
        return False
    if revenue_growth_pct is None or (
        isinstance(revenue_growth_pct, float) and pd.isna(revenue_growth_pct)
    ):
        return False
    if float(revenue_growth_pct) > -REVENUE_DECLINE_THRESHOLD:
        return False
    if free_cashflow is None or free_cashflow_prev is None:
        return False
    if isinstance(free_cashflow, float) and pd.isna(free_cashflow):
        return False
    if isinstance(free_cashflow_prev, float) and pd.isna(free_cashflow_prev):
        return False
    fcf_growth = compute_yoy_growth_rate(float(free_cashflow), float(free_cashflow_prev))
    if fcf_growth is None or fcf_growth < FCF_RISE_THRESHOLD:
        return False
    return True


def framework_backlog_inflates_growth(
    *,
    revenue_growth_pct: float | None,
    earnings_growth: float | None,
) -> bool:
    """Yahoo-style growth can treat framework/order-book wins as revenue momentum."""
    if revenue_growth_pct is None or earnings_growth is None:
        return False
    if float(revenue_growth_pct) >= FRAMEWORK_BACKLOG_GROWTH_FLOOR:
        return False
    return float(earnings_growth) > float(revenue_growth_pct)


def suppress_framework_backlog_earnings_growth(
    earnings_growth: float | None,
    revenue_growth_pct: float | None,
) -> tuple[float | None, bool]:
    if not framework_backlog_inflates_growth(
        revenue_growth_pct=revenue_growth_pct,
        earnings_growth=earnings_growth,
    ):
        return earnings_growth, False
    capped = min(float(earnings_growth), float(revenue_growth_pct))
    return capped, True


def _ch_annual_year_in_numbers_candidates(
    ticker: str,
    output_dir: Path | None = None,
) -> list[Path]:
    ticker = ticker.strip().upper()
    candidates: list[Path] = []
    if output_dir is not None:
        base = Path(output_dir) / "research" / ticker / "sources"
        candidates.append(base / "ch_annual_year_in_numbers.json")
        candidates.append(base / "financials_annual.json")
    for root in _RESEARCH_ROOTS:
        base = root / ticker / "sources"
        candidates.append(base / "ch_annual_year_in_numbers.json")
        candidates.append(base / "financials_annual.json")
    return candidates


def load_ch_annual_year_in_numbers(
    ticker: str,
    *,
    output_dir: Path | None = None,
) -> dict[str, Any] | None:
    """Load Companies House ``YYYY in numbers`` series from cached research JSON."""
    for path in _ch_annual_year_in_numbers_candidates(ticker, output_dir):
        resolved = resolve_json_path(path)
        if resolved is None:
            continue
        try:
            payload = read_json(resolved)
        except (OSError, ValueError, TypeError):
            continue
        if not isinstance(payload, dict):
            continue
        if path.name == "financials_annual.json":
            embedded = payload.get("ch_annual_year_in_numbers")
            if isinstance(embedded, dict) and embedded.get("years"):
                return embedded
            continue
        if payload.get("years"):
            return payload

    for index_path in _filings_index_candidates(ticker, output_dir):
        resolved = resolve_json_path(index_path)
        if resolved is None:
            continue
        filings_dir = resolved.parent
        if not (filings_dir / "filings_index.json").is_file():
            continue
        from value_investor.research.filings import extract_ch_annual_year_in_numbers

        extracted = extract_ch_annual_year_in_numbers(filings_dir, ticker, sources_dir=None)
        if extracted.get("years"):
            return extracted
    return None


def secured_workload_to_revenue_exceeds_threshold(
    ch_payload: dict[str, Any] | None,
    *,
    threshold: float = SECURED_WORKLOAD_TO_REVENUE_THRESHOLD,
) -> bool:
    if not ch_payload:
        return False
    ratio = ch_payload.get("latest_secured_workload_to_revenue_ratio")
    if ratio is None:
        years = ch_payload.get("years") or []
        if years:
            ratio = years[-1].get("secured_workload_to_revenue_ratio")
    if ratio is None:
        return False
    return float(ratio) > threshold


def adjusted_margin_at_multi_year_high(ch_payload: dict[str, Any] | None) -> bool:
    """True when the latest CH adjusted operating margin is the series high."""
    if not ch_payload:
        return False
    years = ch_payload.get("years") or []
    margins = [
        float(row["adjusted_operating_margin_pct"])
        for row in years
        if row.get("adjusted_operating_margin_pct") is not None
    ]
    if len(margins) < 2:
        return False
    latest = margins[-1]
    return latest >= max(margins[:-1])


def ch_backlog_margin_cyclical_detected(ch_payload: dict[str, Any] | None) -> bool:
    """High secured-workload/revenue with peak adjusted margins — cyclical peak risk."""
    return secured_workload_to_revenue_exceeds_threshold(
        ch_payload
    ) and adjusted_margin_at_multi_year_high(ch_payload)


def ch_backlog_margin_cyclical_for_ticker(
    ticker: str,
    *,
    output_dir: Path | None = None,
) -> bool:
    payload = load_ch_annual_year_in_numbers(ticker, output_dir=output_dir)
    return ch_backlog_margin_cyclical_detected(payload)


def enrich_universe_with_uk_contractor_adjustments(
    universe: pd.DataFrame,
    output_dir: Path | None = None,
) -> pd.DataFrame:
    """Cap filing-inconsistent earnings growth for UK contractors; attach revenue YoY."""
    if universe.empty:
        return universe

    out = universe.copy()
    for col in (
        "revenue_growth_filing_pct",
        "framework_backlog_growth_suppressed",
        "uk_contractor",
        "public_capex_exposure_detected",
        "filing_mix_notes_confirmed",
    ):
        if col not in out.columns:
            out[col] = None

    for index, row in out.iterrows():
        ticker = str(row["ticker"])
        contractor = is_uk_listed_contractor(
            ticker,
            row.get("name"),
            row.get("sector"),
        )
        out.at[index, "uk_contractor"] = contractor
        if not contractor:
            continue

        financials = load_cached_financials(ticker, output_dir=output_dir)
        revenue_growth = extract_filing_revenue_growth_pct(financials)
        if revenue_growth is None:
            existing_revenue_growth = row.get("revenue_growth_filing_pct")
            if existing_revenue_growth is not None and not (
                isinstance(existing_revenue_growth, float) and pd.isna(existing_revenue_growth)
            ):
                revenue_growth = float(existing_revenue_growth)
        if revenue_growth is not None:
            out.at[index, "revenue_growth_filing_pct"] = revenue_growth

        out.at[index, "public_capex_exposure_detected"] = public_capex_exposure_for_ticker(
            ticker,
            output_dir=output_dir,
        )
        mix_confirmed = filing_mix_notes_for_ticker(ticker, output_dir=output_dir)
        out.at[index, "filing_mix_notes_confirmed"] = mix_confirmed

        earnings_growth = row.get("earnings_growth")
        if earnings_growth is not None and not (
            isinstance(earnings_growth, float) and pd.isna(earnings_growth)
        ):
            capped, suppressed = suppress_framework_backlog_earnings_growth(
                float(earnings_growth),
                revenue_growth,
            )
            if suppressed and capped is not None:
                out.at[index, "earnings_growth"] = capped
                out.at[index, "framework_backlog_growth_suppressed"] = True

    return out


def enrich_signals_with_uk_contractor_detection(
    signals: pd.DataFrame,
    *,
    output_dir: Path | None = None,
) -> pd.DataFrame:
    """Pre-set cyclical detection for UK public-capex contractors before cyclical enrich."""
    if signals.empty:
        return signals

    out = signals.copy()
    contractor_flags: list[bool] = []
    detected_flags: list[bool] = []
    public_capex_flags: list[bool] = []
    mix_flags: list[bool] = []
    revenue_fcf_warnings: list[bool] = []
    ch_backlog_margin_flags: list[bool] = []

    for _, row in out.iterrows():
        ticker = str(row["ticker"])
        contractor = bool(row.get("uk_contractor")) or is_uk_listed_contractor(
            ticker,
            row.get("name"),
            row.get("sector"),
        )

        public_capex = row.get("public_capex_exposure_detected")
        if public_capex is not None and not (
            isinstance(public_capex, float) and pd.isna(public_capex)
        ):
            public_capex_detected = bool(public_capex)
        elif contractor:
            public_capex_detected = public_capex_exposure_for_ticker(
                ticker,
                output_dir=output_dir,
            )
        else:
            public_capex_detected = False

        mix_flag = row.get("filing_mix_notes_confirmed")
        if mix_flag is not None and not (isinstance(mix_flag, float) and pd.isna(mix_flag)):
            mix_confirmed = bool(mix_flag)
        elif contractor:
            mix_confirmed = filing_mix_notes_for_ticker(ticker, output_dir=output_dir)
        else:
            mix_confirmed = False

        revenue_growth = row.get("revenue_growth_filing_pct")
        revenue_growth_pct = (
            float(revenue_growth)
            if revenue_growth is not None
            and not (isinstance(revenue_growth, float) and pd.isna(revenue_growth))
            else None
        )

        free_cashflow = free_cashflow_for_uk_contractor_overlay(row)
        fcf_prev = row.get("free_cashflow_prev")
        free_cashflow_prev = (
            float(fcf_prev)
            if fcf_prev is not None and not (isinstance(fcf_prev, float) and pd.isna(fcf_prev))
            else None
        )

        rev_fcf_warning = contractor and revenue_fcf_divergence_warning(
            revenue_growth_pct=revenue_growth_pct,
            free_cashflow=free_cashflow,
            free_cashflow_prev=free_cashflow_prev,
            mix_notes_confirmed=mix_confirmed,
        )

        ch_backlog_raw = row.get("uk_contractor_ch_backlog_margin_cyclical_detected")
        if ch_backlog_raw is not None and not (
            isinstance(ch_backlog_raw, float) and pd.isna(ch_backlog_raw)
        ):
            ch_backlog_margin_detected = bool(ch_backlog_raw)
        elif contractor:
            ch_payload = load_ch_annual_year_in_numbers(ticker, output_dir=output_dir)
            ch_backlog_margin_detected = ch_backlog_margin_cyclical_detected(ch_payload)
        else:
            ch_backlog_margin_detected = False

        existing_cyclical = row.get("cyclical_exposure_detected")
        cyclical_detected = False
        if existing_cyclical is not None and not (
            isinstance(existing_cyclical, float) and pd.isna(existing_cyclical)
        ):
            cyclical_detected = bool(existing_cyclical)
        if contractor and public_capex_detected:
            cyclical_detected = True
        if contractor and ch_backlog_margin_detected:
            cyclical_detected = True

        contractor_flags.append(contractor)
        detected_flags.append(cyclical_detected)
        public_capex_flags.append(public_capex_detected)
        mix_flags.append(mix_confirmed)
        revenue_fcf_warnings.append(rev_fcf_warning)
        ch_backlog_margin_flags.append(ch_backlog_margin_detected)

    out["uk_contractor"] = contractor_flags
    out["cyclical_exposure_detected"] = detected_flags
    out["public_capex_exposure_detected"] = public_capex_flags
    out["filing_mix_notes_confirmed"] = mix_flags
    out["uk_contractor_revenue_fcf_warning"] = revenue_fcf_warnings
    out["uk_contractor_ch_backlog_margin_cyclical_detected"] = ch_backlog_margin_flags
    return out


def uk_contractor_ch_backlog_margin_cyclical_overlay_triggered(
    *,
    uk_contractor: bool,
    ch_backlog_margin_cyclical_detected: bool,
    passed_families: str | None,
) -> bool:
    if not uk_contractor or not ch_backlog_margin_cyclical_detected:
        return False
    return quality_family_passed(passed_families)


def uk_contractor_cyclical_overlay_triggered(
    *,
    uk_contractor: bool,
    public_capex_detected: bool,
    passed_families: str | None,
    revenue_fcf_warning: bool,
) -> bool:
    if not uk_contractor or not public_capex_detected:
        return False
    if not quality_family_passed(passed_families):
        return False
    return revenue_fcf_warning


def uk_contractor_cash_conversion_overlay_triggered(
    *,
    uk_contractor: bool,
    passed_families: str | None,
    revenue_fcf_warning: bool,
) -> bool:
    if not uk_contractor:
        return False
    if not quality_family_passed(passed_families):
        return False
    return revenue_fcf_warning


_SIGNAL_RANK = {
    "strong_buy": 4,
    "buy": 3,
    "hold": 2,
    "avoid": 1,
    "insufficient_data": 0,
}


def _more_conservative_signal(current: str, candidate: str) -> str:
    current_rank = _SIGNAL_RANK.get(current, 0)
    candidate_rank = _SIGNAL_RANK.get(candidate, 0)
    return current if current_rank <= candidate_rank else candidate


def uk_contractor_cyclical_overlay_should_apply(
    *,
    uk_contractor: bool,
    passed_families: str | None,
    ch_backlog_margin_cyclical_detected: bool,
    public_capex_detected: bool,
    revenue_fcf_warning: bool,
) -> bool:
    """True when UK contractor backlog/margin or public-capex cyclical hooks fire."""
    if uk_contractor_ch_backlog_margin_cyclical_overlay_triggered(
        uk_contractor=uk_contractor,
        ch_backlog_margin_cyclical_detected=ch_backlog_margin_cyclical_detected,
        passed_families=passed_families,
    ):
        return True
    return uk_contractor_cyclical_overlay_triggered(
        uk_contractor=uk_contractor,
        public_capex_detected=public_capex_detected,
        passed_families=passed_families,
        revenue_fcf_warning=revenue_fcf_warning,
    )


def refresh_uk_contractor_overlays_after_primary_fcf(
    signals: pd.DataFrame,
    *,
    output_dir: Path | None = None,
) -> pd.DataFrame:
    """Re-apply UK contractor detection after primary FCF / screen TTM harmonisation."""
    return enrich_signals_with_uk_contractor_detection(signals, output_dir=output_dir)


def resolve_uk_contractor_overlay_inputs(
    snapshot: dict[str, Any],
    *,
    output_dir: Path | None = None,
) -> dict[str, Any]:
    """Derive UK contractor overlay flags from a screening snapshot row."""
    detected = enrich_signals_with_uk_contractor_detection(
        pd.DataFrame([snapshot]),
        output_dir=output_dir,
    )
    row = detected.iloc[0]
    ticker = str(snapshot.get("ticker") or "")
    contractor = bool(row.get("uk_contractor")) or is_uk_listed_contractor(
        ticker,
        snapshot.get("name"),
        snapshot.get("sector"),
    )
    return {
        "uk_contractor": contractor,
        "public_capex_exposure_detected": bool(row.get("public_capex_exposure_detected")),
        "filing_mix_notes_confirmed": bool(row.get("filing_mix_notes_confirmed")),
        "uk_contractor_revenue_fcf_warning": bool(row.get("uk_contractor_revenue_fcf_warning")),
        "uk_contractor_ch_backlog_margin_cyclical_detected": bool(
            row.get("uk_contractor_ch_backlog_margin_cyclical_detected")
        ),
        "cyclical_exposure_detected": bool(row.get("cyclical_exposure_detected")),
    }


def apply_uk_contractor_cyclical_export_enforcement(
    *,
    signal: str,
    adjusted_signal: str,
    cyclical_exposure_overlay: bool = False,
    uk_contractor: bool = False,
    passed_families: str | None = None,
    ch_backlog_margin_cyclical_detected: bool = False,
    public_capex_detected: bool = False,
    revenue_fcf_warning: bool = False,
) -> tuple[bool, str]:
    """Re-apply UK contractor cyclical caps on export/snapshot paths."""
    from value_investor.scoring.cyclical_exposure_overlay import (
        cap_signal_for_cyclical_exposure_overlay,
    )

    if cyclical_exposure_overlay:
        capped = cap_signal_for_cyclical_exposure_overlay(signal)
        return True, _more_conservative_signal(adjusted_signal, capped)
    if not uk_contractor_cyclical_overlay_should_apply(
        uk_contractor=uk_contractor,
        passed_families=passed_families,
        ch_backlog_margin_cyclical_detected=ch_backlog_margin_cyclical_detected,
        public_capex_detected=public_capex_detected,
        revenue_fcf_warning=revenue_fcf_warning,
    ):
        return False, adjusted_signal
    capped = cap_signal_for_cyclical_exposure_overlay(signal)
    return True, _more_conservative_signal(adjusted_signal, capped)


def apply_uk_contractor_cash_conversion_export_enforcement(
    *,
    signal: str,
    adjusted_signal: str,
    cash_conversion_overlay: bool = False,
    uk_contractor: bool = False,
    passed_families: str | None = None,
    revenue_fcf_warning: bool = False,
) -> tuple[bool, str]:
    """Re-apply UK contractor cash-conversion caps on export/snapshot paths."""
    from value_investor.scoring.cash_conversion_overlay import (
        cap_signal_for_cash_conversion_overlay,
    )

    if cash_conversion_overlay:
        capped = cap_signal_for_cash_conversion_overlay(signal)
        return True, _more_conservative_signal(adjusted_signal, capped)
    if not uk_contractor_cash_conversion_overlay_triggered(
        uk_contractor=uk_contractor,
        passed_families=passed_families,
        revenue_fcf_warning=revenue_fcf_warning,
    ):
        return False, adjusted_signal
    capped = cap_signal_for_cash_conversion_overlay(signal)
    return True, _more_conservative_signal(adjusted_signal, capped)


UK_CONTRACTOR_SNAPSHOT_PERSIST_KEYS = (
    "uk_contractor",
    "public_capex_exposure_detected",
    "public_capex",
    "filing_mix_notes_confirmed",
    "uk_contractor_revenue_fcf_warning",
    "uk_contractor_ch_backlog_margin_cyclical_detected",
    "scoring_sector",
    "peer_group_override",
)


def persist_sector_override_and_contractor_snapshot_fields(
    snapshot: dict[str, Any],
    *,
    output_dir: Path | None = None,
) -> dict[str, Any]:
    """Persist UK contractor taxonomy and sector override registry fields on export rows."""
    from value_investor.scoring.sector_overrides import (
        classification_sector_for_row,
        resolve_scoring_sector,
    )

    updated = dict(snapshot)
    flags = resolve_uk_contractor_overlay_inputs(updated, output_dir=output_dir)
    updated.update(flags)
    updated["public_capex"] = bool(flags.get("public_capex_exposure_detected"))

    ticker = updated.get("ticker")
    sector = updated.get("sector")
    name = updated.get("name")
    source_sector = classification_sector_for_row(sector, updated.get("source_sector"))
    classify_sector = source_sector or _as_text(sector)
    scoring_sector = resolve_scoring_sector(ticker, classify_sector or sector, name)
    if scoring_sector is not None:
        updated["scoring_sector"] = scoring_sector
    if source_sector:
        updated["source_sector"] = source_sector
    sector_label = source_sector or _as_text(sector)
    updated["peer_group_override"] = bool(
        scoring_sector and sector_label and scoring_sector != sector_label
    )
    return updated


def enforce_uk_contractor_overlays_in_snapshot(
    snapshot: dict[str, Any],
    *,
    output_dir: Path | None = None,
) -> dict[str, Any]:
    """Backfill UK contractor flags and cap adjusted_signal on screening export."""
    updated = dict(snapshot)
    screen_signal = str(updated.get("signal") or "hold")
    adjusted = str(updated.get("adjusted_signal") or screen_signal)
    passed_families = updated.get("passed_families")

    flags = resolve_uk_contractor_overlay_inputs(updated, output_dir=output_dir)
    updated.update(flags)

    cyclical_overlay_flag = bool(updated.get("cyclical_exposure_overlay"))
    cyclical_applies, cyclical_adjusted = apply_uk_contractor_cyclical_export_enforcement(
        signal=screen_signal,
        adjusted_signal=adjusted,
        cyclical_exposure_overlay=cyclical_overlay_flag,
        uk_contractor=bool(flags["uk_contractor"]),
        passed_families=passed_families,
        ch_backlog_margin_cyclical_detected=bool(
            flags["uk_contractor_ch_backlog_margin_cyclical_detected"]
        ),
        public_capex_detected=bool(flags["public_capex_exposure_detected"]),
        revenue_fcf_warning=bool(flags["uk_contractor_revenue_fcf_warning"]),
    )
    if cyclical_applies:
        updated["cyclical_exposure_overlay"] = True
        updated["adjusted_signal"] = cyclical_adjusted
        adjusted = cyclical_adjusted
    elif cyclical_adjusted != adjusted:
        updated["adjusted_signal"] = cyclical_adjusted
        adjusted = cyclical_adjusted

    cash_overlay_flag = bool(updated.get("cash_conversion_overlay"))
    cash_applies, cash_adjusted = apply_uk_contractor_cash_conversion_export_enforcement(
        signal=screen_signal,
        adjusted_signal=adjusted,
        cash_conversion_overlay=cash_overlay_flag,
        uk_contractor=bool(flags["uk_contractor"]),
        passed_families=passed_families,
        revenue_fcf_warning=bool(flags["uk_contractor_revenue_fcf_warning"]),
    )
    if cash_applies:
        updated["cash_conversion_overlay"] = True
        updated["adjusted_signal"] = cash_adjusted
    elif cash_adjusted != adjusted:
        updated["adjusted_signal"] = cash_adjusted

    return persist_sector_override_and_contractor_snapshot_fields(
        updated,
        output_dir=output_dir,
    )

"""Healthcare sector cash-quality overlay — cap adjusted signals on weak FCF + Piotroski."""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

import pandas as pd

from value_investor.models.piotroski import piotroski_snapshot_from_result
from value_investor.scoring.fcf import screen_ttm_from_row

_SIGNAL_RANK = {
    "strong_buy": 4,
    "buy": 3,
    "hold": 2,
    "avoid": 1,
    "insufficient_data": 0,
}

HEALTHCARE_SECTOR_FRAGMENTS = ("healthcare", "health care")
PIOTROSKI_WEAK_THRESHOLD = 4


def trailing_free_cashflow_for_healthcare_overlay(row: pd.Series) -> float | None:
    """Yahoo trailing FCF for healthcare overlay; not filing-aligned canonical."""
    return screen_ttm_from_row(row)


def is_healthcare_sector(sector: str | None) -> bool:
    if not sector:
        return False
    norm = str(sector).strip().lower()
    return any(fragment in norm for fragment in HEALTHCARE_SECTOR_FRAGMENTS)


def _parse_list_field(value: Any) -> list[str]:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return []
    if isinstance(value, list):
        return [str(v) for v in value]
    if isinstance(value, str):
        text = value.strip()
        if not text or text == "[]":
            return []
        try:
            parsed = ast.literal_eval(text)
            if isinstance(parsed, list):
                return [str(v) for v in parsed]
        except (SyntaxError, ValueError):
            return [text]
    return []


def piotroski_score_from_model_row(model_row: pd.Series) -> int | None:
    details = model_row.get("details")
    if isinstance(details, str) and details.strip():
        try:
            parsed = ast.literal_eval(details)
            details = parsed if isinstance(parsed, dict) else None
        except (SyntaxError, ValueError):
            details = None
    elif not isinstance(details, dict):
        details = None

    snapshot = piotroski_snapshot_from_result(
        passed=bool(model_row.get("passed")),
        score=float(model_row.get("score") or 0),
        reasons=_parse_list_field(model_row.get("reasons")),
        failed_criteria=_parse_list_field(model_row.get("failed_criteria")),
        details=details,
    )
    score = snapshot.get("score")
    return int(score) if score is not None else None


def piotroski_score_for_ticker(ticker_models: pd.DataFrame) -> int | None:
    if ticker_models.empty or "model_id" not in ticker_models.columns:
        return None
    piotroski = ticker_models[ticker_models["model_id"] == "piotroski_f"]
    if piotroski.empty:
        return None
    return piotroski_score_from_model_row(piotroski.iloc[0])


def healthcare_overlay_triggered(
    *,
    sector: str | None,
    free_cashflow: float | None,
    piotroski_f_score: int | None,
) -> bool:
    if not is_healthcare_sector(sector):
        return False
    if free_cashflow is None or (isinstance(free_cashflow, float) and pd.isna(free_cashflow)):
        return False
    if float(free_cashflow) >= 0:
        return False
    if piotroski_f_score is None:
        return False
    return int(piotroski_f_score) <= PIOTROSKI_WEAK_THRESHOLD


def cap_signal_for_healthcare_overlay(signal: str) -> str:
    """Cap at research-equivalent caution: strong_buy -> buy, buy -> hold."""
    if signal == "strong_buy":
        return "buy"
    if signal == "buy":
        return "hold"
    return signal


def _more_conservative_signal(current: str, candidate: str) -> str:
    current_rank = _SIGNAL_RANK.get(current, 0)
    candidate_rank = _SIGNAL_RANK.get(candidate, 0)
    return current if current_rank <= candidate_rank else candidate


def apply_healthcare_overlay_to_signal(
    signal: str,
    *,
    sector: str | None,
    free_cashflow: float | None,
    piotroski_f_score: int | None,
    adjusted_signal: str | None = None,
) -> tuple[bool, str]:
    """Return overlay flag and conservative adjusted signal."""
    base_adjusted = adjusted_signal or signal
    if not healthcare_overlay_triggered(
        sector=sector,
        free_cashflow=free_cashflow,
        piotroski_f_score=piotroski_f_score,
    ):
        return False, base_adjusted
    capped = cap_signal_for_healthcare_overlay(signal)
    return True, _more_conservative_signal(base_adjusted, capped)


def apply_healthcare_export_enforcement(
    *,
    signal: str,
    adjusted_signal: str,
    healthcare_overlay: bool = False,
    sector: str | None = None,
    free_cashflow: float | None = None,
    piotroski_f_score: int | None = None,
) -> tuple[bool, str]:
    """Re-apply healthcare cash-quality caps on export/snapshot paths."""
    if healthcare_overlay:
        capped = cap_signal_for_healthcare_overlay(signal)
        return True, _more_conservative_signal(adjusted_signal, capped)
    triggered, merged = apply_healthcare_overlay_to_signal(
        signal,
        sector=sector,
        free_cashflow=free_cashflow,
        piotroski_f_score=piotroski_f_score,
        adjusted_signal=adjusted_signal,
    )
    if not triggered:
        return False, adjusted_signal
    return True, merged


def piotroski_f_score_int_from_snapshot(value: Any) -> int | None:
    """Coerce a Piotroski payload on a screening snapshot to an integer F-score."""
    if isinstance(value, dict):
        value = value.get("score")
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, float) and pd.isna(value):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def enforce_healthcare_negative_fcf_overlay_in_snapshot(
    snapshot: dict[str, Any],
    *,
    model_results: pd.DataFrame | None = None,
    fcf_bundle: dict[str, Any] | None = None,
    harmonize_fcf: bool = False,
) -> dict[str, Any]:
    """Cap buy-tier signals for healthcare when trailing screen TTM FCF is negative and Piotroski is weak.

    Uses Yahoo/screen trailing FCF (not reconciled filing primary) so HIK-style positive canonical
    FCF with negative trailing still triggers. When ``harmonize_fcf`` is true, primary FCF fields
    are aligned before evaluating the overlay (export guard tail path).
    """
    from value_investor.scoring.fcf import harmonize_snapshot_fcf_for_sector_overlay_registry

    updated = dict(snapshot)
    if harmonize_fcf:
        updated = harmonize_snapshot_fcf_for_sector_overlay_registry(
            updated,
            fcf_bundle=fcf_bundle,
        )

    screen_signal = str(updated.get("signal") or "hold")
    adjusted_signal = str(updated.get("adjusted_signal") or screen_signal)

    piotroski_f_score = piotroski_f_score_int_from_snapshot(updated.get("piotroski_f_score"))
    if piotroski_f_score is None and model_results is not None and not model_results.empty:
        ticker = str(updated.get("ticker") or "")
        if ticker:
            piotroski_f_score = piotroski_score_for_ticker(
                model_results[model_results["ticker"] == ticker]
            )

    trailing_fcf = trailing_free_cashflow_for_healthcare_overlay(pd.Series(updated))
    hc_overlay, hc_adjusted = apply_healthcare_export_enforcement(
        signal=screen_signal,
        adjusted_signal=adjusted_signal,
        healthcare_overlay=bool(updated.get("healthcare_overlay")),
        sector=updated.get("sector"),
        free_cashflow=trailing_fcf,
        piotroski_f_score=piotroski_f_score,
    )
    if hc_overlay:
        updated["healthcare_overlay"] = True
        updated["adjusted_signal"] = hc_adjusted
    elif hc_adjusted != adjusted_signal:
        updated["adjusted_signal"] = hc_adjusted
    return updated


def refresh_healthcare_overlays_after_primary_fcf(
    signals: pd.DataFrame,
    model_results: pd.DataFrame,
    *,
    output_dir: Path | None = None,
) -> pd.DataFrame:
    """Re-apply healthcare caps after primary FCF / screen TTM harmonisation."""
    from value_investor.scoring.healthcare_price_erosion_overlay import (
        enrich_signals_with_healthcare_price_erosion_overlay,
    )

    refreshed = enrich_signals_with_healthcare_overlay(signals, model_results)
    return enrich_signals_with_healthcare_price_erosion_overlay(
        refreshed,
        model_results,
        output_dir=output_dir,
    )


def enrich_signals_with_healthcare_overlay(
    signals: pd.DataFrame,
    model_results: pd.DataFrame,
) -> pd.DataFrame:
    """Add healthcare overlay flag and cap ``adjusted_signal`` when triggered."""
    out = signals.copy()
    flags: list[bool] = []
    adjusted: list[str] = []

    for _, row in out.iterrows():
        ticker = str(row["ticker"])
        ticker_models = model_results[model_results["ticker"] == ticker]
        free_cashflow = trailing_free_cashflow_for_healthcare_overlay(row)
        existing = row.get("adjusted_signal")
        existing_adjusted = (
            str(existing)
            if existing is not None and not (isinstance(existing, float) and pd.isna(existing))
            else None
        )
        triggered, new_adjusted = apply_healthcare_overlay_to_signal(
            str(row.get("signal") or "hold"),
            sector=row.get("sector"),
            free_cashflow=free_cashflow,
            piotroski_f_score=piotroski_score_for_ticker(ticker_models),
            adjusted_signal=existing_adjusted,
        )
        flags.append(triggered)
        adjusted.append(new_adjusted)

    out["healthcare_overlay"] = flags
    out["adjusted_signal"] = adjusted
    return out

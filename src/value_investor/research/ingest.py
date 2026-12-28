"""Fetch and cache financial history and news for research."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import shutil
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from html import unescape
from pathlib import Path
from typing import Any

import pandas as pd
import yfinance as yf

logger = logging.getLogger(__name__)

FINANCIAL_YEARS = 5
# Fetch window. Stored series can be longer: quarterly_history_backfill keeps
# QUARTERLY_HISTORY_KEEP periods and TTM consumers still sum this many newest.
FINANCIAL_QUARTERS = 4
NEWS_LOOKBACK_DAYS = 365
GOOGLE_NEWS_MAX_ITEMS = 40
YFINANCE_NEWS_MAX_ITEMS = 30
USER_AGENT = "value-investor-research/0.1"


def _strip_html(text: str) -> str:
    cleaned = re.sub(r"<[^>]+>", " ", text or "")
    return re.sub(r"\s+", " ", unescape(cleaned)).strip()


def _df_years(
    df: pd.DataFrame | None, *, max_years: int = FINANCIAL_YEARS
) -> dict[str, dict[str, float | None]]:
    if df is None or df.empty:
        return {}
    out: dict[str, dict[str, float | None]] = {}
    for column in list(df.columns)[:max_years]:
        year = str(column.year) if hasattr(column, "year") else str(column)[:4]
        year_rows: dict[str, float | None] = {}
        for label, value in df[column].items():
            if pd.notna(value):
                try:
                    year_rows[str(label)] = float(value)
                except (TypeError, ValueError):
                    year_rows[str(label)] = None
        out[year] = year_rows
    return out


def _period_key(column: Any) -> str:
    if hasattr(column, "strftime"):
        return column.strftime("%Y-%m-%d")
    text = str(column)
    return text[:10] if len(text) >= 10 else text


def _df_periods(
    df: pd.DataFrame | None, *, max_periods: int = FINANCIAL_QUARTERS
) -> dict[str, dict[str, float | None]]:
    """Serialize quarterly statement columns keyed by period-end ISO date."""
    if df is None or df.empty:
        return {}
    out: dict[str, dict[str, float | None]] = {}
    for column in list(df.columns)[:max_periods]:
        period = _period_key(column)
        period_rows: dict[str, float | None] = {}
        for label, value in df[column].items():
            if pd.notna(value):
                try:
                    period_rows[str(label)] = float(value)
                except (TypeError, ValueError):
                    period_rows[str(label)] = None
        out[period] = period_rows
    return out


# yfinance cash-flow label variants (mirrors value_investor.financials aliases).
_CASHFLOW_LABEL_ALIASES: dict[str, list[str]] = {
    "operating_cashflow": [
        "Operating Cash Flow",
        "Cash Flow From Continuing Operating Activities",
        "Total Cash From Operating Activities",
        "Cash from Operating Activities",
    ],
    "free_cashflow": [
        "Free Cash Flow",
    ],
}

_CAPEX_LABELS = [
    "Capital Expenditure",
    "Capital Expenditures",
    "Purchase Of PPE",
    "Purchase Of Property Plant And Equipment",
]

_QUARTERLY_CASHFLOW_ATTRS = (
    "quarterly_cashflow",
    "quarterly_cash_flow",
)

_QUARTERLY_INCOME_ATTRS = (
    "quarterly_financials",
    "quarterly_income_stmt",
)

_INCOME_EPS_LABELS = [
    "Diluted EPS",
    "Basic EPS",
]

_INCOME_REVENUE_LABELS = [
    "Total Revenue",
    "Operating Revenue",
    "Revenue",
]

_TTM_CASHFLOW_METRIC_KEYS = (
    "operating_cashflow_ttm",
    "capital_expenditure_ttm",
    "free_cashflow_ttm",
)

CASHFLOW_METRIC_KEYS = tuple(_CASHFLOW_LABEL_ALIASES.keys())


def _canonical_financials_ticker(ticker: str) -> str:
    from value_investor.fetch import repair_mangled_yahoo_ticker, resolve_yahoo_ticker

    return resolve_yahoo_ticker(repair_mangled_yahoo_ticker(str(ticker or ""))).strip().upper()


def financials_annual_matches_ticker(financials: dict[str, Any], ticker: str) -> bool:
    """True when ``financials_annual.json`` payload belongs to the requested ticker."""
    expected = _canonical_financials_ticker(ticker)
    if not expected:
        return False
    payload_ticker = str(financials.get("ticker") or "").strip()
    if not payload_ticker:
        return True
    return _canonical_financials_ticker(payload_ticker) == expected


def _cashflow_metric_value_missing(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, float) and pd.isna(value):
        return True
    try:
        return bool(pd.isna(float(value)))
    except (TypeError, ValueError):
        return False


def company_metrics_cashflow_field_missing(metrics: Any, key: str) -> bool:
    """True when ``key`` is unset or NaN on a ``CompanyMetrics`` instance or metrics dict."""
    if hasattr(metrics, key):
        return _cashflow_metric_value_missing(getattr(metrics, key, None))
    if isinstance(metrics, dict):
        return _cashflow_metric_value_missing(metrics.get(key))
    return True


_YFINANCE_CASHFLOW_CAMEL_TO_LABEL: dict[str, str] = {
    "OperatingCashFlow": "Operating Cash Flow",
    "FreeCashFlow": "Free Cash Flow",
    "CapitalExpenditure": "Capital Expenditure",
}


def _is_lse_yahoo_ticker(ticker: str) -> bool:
    return str(ticker or "").strip().upper().endswith(".L")


def _normalize_yfinance_cashflow_df(df: pd.DataFrame) -> pd.DataFrame:
    """Map yfinance camelCase cash-flow row labels to quote-summary spellings."""
    if df is None or df.empty:
        return df
    renamed = df.rename(index=_YFINANCE_CASHFLOW_CAMEL_TO_LABEL)
    return renamed


def _resolve_yahoo_quarterly_cashflow_df(
    stock: Any,
    *,
    ticker: str = "",
) -> tuple[pd.DataFrame | None, str | None]:
    """Return the first non-empty quarterly cash-flow frame exposed by yfinance."""
    for attr in _QUARTERLY_CASHFLOW_ATTRS:
        df = getattr(stock, attr, None)
        if df is not None and not df.empty:
            return _normalize_yfinance_cashflow_df(df), attr
    for method_name in ("get_cashflow", "get_cash_flow"):
        method = getattr(stock, method_name, None)
        if not callable(method):
            continue
        try:
            df = method(freq="quarterly")
        except (TypeError, ValueError):
            continue
        if df is not None and not df.empty:
            return _normalize_yfinance_cashflow_df(df), f"{method_name}(quarterly)"
    if _is_lse_yahoo_ticker(ticker):
        for method_name in ("get_cashflow", "get_cash_flow"):
            method = getattr(stock, method_name, None)
            if not callable(method):
                continue
            try:
                df = method(freq="trailing")
            except (TypeError, ValueError):
                continue
            if df is not None and not df.empty:
                return _normalize_yfinance_cashflow_df(df), f"{method_name}(trailing)"
    return None, None


def _resolve_yahoo_quarterly_income_df(stock: Any) -> tuple[pd.DataFrame | None, str | None]:
    """Return the first non-empty quarterly income frame exposed by yfinance."""
    for attr in _QUARTERLY_INCOME_ATTRS:
        df = getattr(stock, attr, None)
        if df is not None and not df.empty:
            return df, attr
    for method_name in ("get_income_stmt", "get_financials"):
        method = getattr(stock, method_name, None)
        if not callable(method):
            continue
        try:
            df = method(freq="quarterly")
        except (TypeError, ValueError):
            continue
        if df is not None and not df.empty:
            return df, f"{method_name}(quarterly)"
    return None, None


def yahoo_quarterly_cashflow_suppressed(financials: dict[str, Any]) -> bool:
    """True when Yahoo quarterlies cannot support mechanical TTM cash-flow reconciliation."""
    cashflow_metrics = financials.get("cashflow_metrics") or {}
    quarterly_empty = not quarterly_cashflow_has_usable_series(
        financials.get("quarterly_cashflow") or {}
    )
    return bool(cashflow_metrics.get("ttm_cashflow_suppressed")) or quarterly_empty


def quarterly_cashflow_has_usable_series(quarterly: dict[str, Any]) -> bool:
    """True when at least one quarterly period has OCF, FCF, or capex lines."""
    if not quarterly:
        return False
    for rows in quarterly.values():
        if not rows:
            continue
        if _annual_label_value(rows, _CASHFLOW_LABEL_ALIASES["operating_cashflow"]) is not None:
            return True
        if _annual_label_value(rows, _CASHFLOW_LABEL_ALIASES["free_cashflow"]) is not None:
            return True
        if _annual_label_value(rows, _CAPEX_LABELS) is not None:
            return True
    return False


def quarterly_income_has_usable_series(quarterly: dict[str, Any]) -> bool:
    """True when at least one quarterly period has EPS or revenue lines."""
    if not quarterly:
        return False
    for rows in quarterly.values():
        if not rows:
            continue
        if _annual_label_value(rows, _INCOME_EPS_LABELS) is not None:
            return True
        if _annual_label_value(rows, _INCOME_REVENUE_LABELS) is not None:
            return True
    return False


def apply_ttm_cashflow_gate(
    financials: dict[str, Any],
    metrics: dict[str, Any],
) -> dict[str, Any]:
    """Drop mechanical TTM metrics and flag when the quarterly cash-flow series is empty."""
    if quarterly_cashflow_has_usable_series(financials.get("quarterly_cashflow") or {}):
        return metrics

    gated = dict(metrics)
    for key in _TTM_CASHFLOW_METRIC_KEYS:
        gated.pop(key, None)
    gated["ttm_cashflow_suppressed"] = True
    gated["ttm_cashflow_suppressed_reason"] = "quarterly_cashflow_empty"
    return gated


def _sorted_financial_years(section: dict[str, Any]) -> list[str]:
    return sorted((str(year) for year in section.keys()), reverse=True)


def _sorted_period_keys(section: dict[str, Any]) -> list[str]:
    return sorted((str(key) for key in section.keys()), reverse=True)


def _annual_label_value(year_rows: dict[str, Any], labels: list[str]) -> float | None:
    for label in labels:
        value = year_rows.get(label)
        if value is None:
            continue
        try:
            number = float(value)
        except (TypeError, ValueError):
            continue
        if pd.notna(number):
            return number
    return None


def extract_ttm_cashflow_metrics_from_quarterly(
    financials: dict[str, Any],
    *,
    max_quarters: int = FINANCIAL_QUARTERS,
) -> dict[str, float | None]:
    """Sum the latest quarterly cash-flow lines into trailing-twelve-month metrics."""
    quarterly = financials.get("quarterly_cashflow") or {}
    if not quarterly:
        return {}

    periods = _sorted_period_keys(quarterly)[:max_quarters]
    if not periods:
        return {}

    ocf_total = 0.0
    capex_total = 0.0
    fcf_total = 0.0
    ocf_count = 0
    capex_count = 0
    fcf_count = 0

    for period in periods:
        rows = quarterly.get(period) or {}
        ocf = _annual_label_value(rows, _CASHFLOW_LABEL_ALIASES["operating_cashflow"])
        capex = _annual_label_value(rows, _CAPEX_LABELS)
        fcf = _annual_label_value(rows, _CASHFLOW_LABEL_ALIASES["free_cashflow"])
        if ocf is not None:
            ocf_total += ocf
            ocf_count += 1
        if capex is not None:
            capex_total += capex
            capex_count += 1
        if fcf is not None:
            fcf_total += fcf
            fcf_count += 1

    trailing_proxy = "(trailing)" in str(financials.get("quarterly_cashflow_source") or "")
    use_period_values = trailing_proxy and len(periods) == 1

    metrics: dict[str, float | None] = {}
    if use_period_values:
        rows = quarterly.get(periods[0]) or {}
        ocf = _annual_label_value(rows, _CASHFLOW_LABEL_ALIASES["operating_cashflow"])
        capex = _annual_label_value(rows, _CAPEX_LABELS)
        fcf = _annual_label_value(rows, _CASHFLOW_LABEL_ALIASES["free_cashflow"])
        if ocf is not None:
            metrics["operating_cashflow_ttm"] = ocf
        if capex is not None:
            metrics["capital_expenditure_ttm"] = capex
        if fcf is not None:
            metrics["free_cashflow_ttm"] = fcf
        elif ocf is not None and capex is not None:
            metrics["free_cashflow_ttm"] = ocf + capex
        return metrics

    if ocf_count:
        metrics["operating_cashflow_ttm"] = ocf_total
    if capex_count:
        metrics["capital_expenditure_ttm"] = capex_total
    if fcf_count:
        metrics["free_cashflow_ttm"] = fcf_total
    elif ocf_count and capex_count and ocf_count == capex_count == len(periods):
        metrics["free_cashflow_ttm"] = ocf_total + capex_total
    return metrics


def extract_cashflow_metrics_from_annual_financials(
    financials: dict[str, Any],
) -> dict[str, float | None]:
    """Extract annual and TTM cash-flow metrics from ``financials_annual.json``."""
    metrics: dict[str, float | None] = {}
    cash_flow = financials.get("cash_flow") or {}
    if cash_flow:
        years = _sorted_financial_years(cash_flow)
        for key, labels in _CASHFLOW_LABEL_ALIASES.items():
            if years:
                metrics[key] = _annual_label_value(cash_flow.get(years[0]) or {}, labels)
            if len(years) > 1:
                metrics[f"{key}_prev"] = _annual_label_value(cash_flow.get(years[1]) or {}, labels)

    metrics.update(extract_ttm_cashflow_metrics_from_quarterly(financials))
    return apply_ttm_cashflow_gate(financials, metrics)


def _reference_cashflow_metrics_from_financials(
    financials: dict[str, Any],
) -> dict[str, float | None]:
    """Resolve OCF/FCF from Yahoo rows, IFRS labels, and stored ``cashflow_metrics``."""
    from value_investor.research.filings import (
        _coerce_cashflow_metric_number,
        _extract_yahoo_statement_cashflow_metrics,
    )

    reference: dict[str, float | None] = dict(
        extract_cashflow_metrics_from_annual_financials(financials) or {}
    )
    for key, value in _extract_yahoo_statement_cashflow_metrics(financials).items():
        if reference.get(key) is None:
            reference[key] = value

    stored = financials.get("cashflow_metrics") or {}
    for key in CASHFLOW_METRIC_KEYS:
        if reference.get(key) is not None:
            continue
        coerced = _coerce_cashflow_metric_number(stored.get(key))
        if coerced is not None:
            reference[key] = coerced
        if reference.get(key) is None:
            coerced_top = _coerce_cashflow_metric_number(financials.get(key))
            if coerced_top is not None:
                reference[key] = coerced_top
    return reference


def apply_cashflow_metrics_fallback(
    metrics: dict[str, Any],
    financials: dict[str, Any] | None,
) -> list[str]:
    """Fill missing cash-flow fields on a metrics dict from annual Yahoo statements."""
    if not isinstance(financials, dict):
        return []
    extracted = _reference_cashflow_metrics_from_financials(financials)
    filled: list[str] = []
    for key in CASHFLOW_METRIC_KEYS:
        if not _cashflow_metric_value_missing(metrics.get(key)):
            continue
        value = extracted.get(key)
        if value is not None:
            metrics[key] = value
            filled.append(key)
    return filled


CASHFLOW_VALIDATION_REL_TOLERANCE = 0.01


def validate_company_metrics_cashflow_against_financials(
    metrics: dict[str, Any],
    financials: dict[str, Any],
    *,
    ticker: str | None = None,
    relative_tolerance: float = CASHFLOW_VALIDATION_REL_TOLERANCE,
) -> dict[str, Any]:
    """Compare OCF/FCF on a metrics dict with values mirrored in ``financials_annual.json``."""
    resolved_ticker = ticker or metrics.get("ticker")
    if resolved_ticker and not financials_annual_matches_ticker(financials, str(resolved_ticker)):
        return {
            "aligned": False,
            "mismatches": {
                "ticker": {
                    "expected": _canonical_financials_ticker(str(resolved_ticker)),
                    "actual": _canonical_financials_ticker(str(financials.get("ticker") or "")),
                }
            },
            "reference": {},
        }

    reference = _reference_cashflow_metrics_from_financials(financials)

    mismatches: dict[str, dict[str, float]] = {}
    for key in CASHFLOW_METRIC_KEYS:
        expected = reference.get(key)
        if expected is None:
            continue
        actual = metrics.get(key)
        if actual is None:
            continue
        try:
            exp_f = float(expected)
            act_f = float(actual)
        except (TypeError, ValueError):
            mismatches[key] = {"expected": float("nan"), "actual": float("nan")}
            continue
        denom = max(abs(exp_f), 1.0)
        if abs(act_f - exp_f) / denom > relative_tolerance:
            mismatches[key] = {"expected": exp_f, "actual": act_f}

    return {
        "aligned": not mismatches,
        "mismatches": mismatches,
        "reference": {
            key: reference[key] for key in CASHFLOW_METRIC_KEYS if reference.get(key) is not None
        },
    }


def _sync_snapshot_cashflow_metrics_block(
    snapshot: dict[str, Any],
    financials: dict[str, Any],
) -> None:
    """Mirror top-level OCF/FCF onto ``cashflow_metrics`` when annual JSON supplies them."""
    nested = dict(snapshot.get("cashflow_metrics") or {})
    changed = False
    for key in CASHFLOW_METRIC_KEYS:
        top = snapshot.get(key)
        if top is None:
            continue
        if nested.get(key) != top:
            nested[key] = top
            changed = True
    extracted = _reference_cashflow_metrics_from_financials(financials)
    for key in CASHFLOW_METRIC_KEYS:
        value = extracted.get(key)
        if value is not None and nested.get(key) is None:
            nested[key] = value
            changed = True
    if changed:
        snapshot["cashflow_metrics"] = nested


def _cashflow_metrics_need_refresh(financials: dict[str, Any]) -> bool:
    """True when annual ``cash_flow`` rows carry OCF but ``cashflow_metrics`` does not."""
    metrics = financials.get("cashflow_metrics") or {}
    if metrics.get("operating_cashflow") is not None:
        return False
    reference = _reference_cashflow_metrics_from_financials(financials)
    return reference.get("operating_cashflow") is not None


def refresh_financials_cashflow_metrics(
    financials: dict[str, Any],
    *,
    sources_dir: Path | None = None,
) -> dict[str, Any]:
    """
    Recompute ``cashflow_metrics`` (annual OCF/FCF and aligned TTM lines) from merged statements.

    Vendor carry-forward can restore ``cash_flow`` rows after the initial Yahoo fetch built
    ``cashflow_metrics``; refresh before persisting so ``CompanyMetrics`` backfill sees OCF.
    """
    from value_investor.research.filings import _financials_with_merged_yahoo_cashflow

    return _financials_with_merged_yahoo_cashflow(financials, sources_dir=sources_dir)


def _financials_with_merged_cashflow_metrics(financials: dict[str, Any]) -> dict[str, Any]:
    """Ensure ``cashflow_metrics`` reflects Yahoo ``cash_flow`` rows for fetch backfill."""
    extracted = _reference_cashflow_metrics_from_financials(financials)
    if not any(extracted.get(key) is not None for key in CASHFLOW_METRIC_KEYS):
        return financials

    merged_metrics = dict(financials.get("cashflow_metrics") or {})
    changed = False
    for key in CASHFLOW_METRIC_KEYS:
        value = extracted.get(key)
        if value is not None and merged_metrics.get(key) != value:
            merged_metrics[key] = value
            changed = True
    if not changed:
        return financials

    updated = dict(financials)
    updated["cashflow_metrics"] = merged_metrics
    return updated


def _cashflow_backfill_score(financials: dict[str, Any]) -> int:
    """Count OCF/FCF fields available from annual rows and stored ``cashflow_metrics``."""
    probe = dict.fromkeys(CASHFLOW_METRIC_KEYS)
    apply_cashflow_metrics_fallback(probe, financials)
    return sum(1 for key in CASHFLOW_METRIC_KEYS if probe.get(key) is not None)


def _resolve_cached_annual_financials(
    ticker: str,
    *,
    output_dir: Path | None = None,
    sources_dir: Path | None = None,
) -> dict[str, Any] | None:
    from value_investor.scoring.fcf import _financials_candidates
    from value_investor.storage import read_json, resolve_json_path

    normalized = ticker.strip().upper()
    candidate_paths: list[Path] = []
    if sources_dir is not None:
        candidate_paths.append(sources_dir / "financials_annual.json")
    if output_dir is not None:
        candidate_paths.append(
            output_dir / "research" / normalized / "sources" / "financials_annual.json"
        )
    candidate_paths.extend(_financials_candidates(normalized, output_dir))

    best: dict[str, Any] | None = None
    best_score = -1
    seen_paths: set[str] = set()

    for path in candidate_paths:
        resolved = resolve_json_path(path)
        if resolved is None:
            continue
        path_key = str(resolved)
        if path_key in seen_paths:
            continue
        seen_paths.add(path_key)
        try:
            payload = read_json(resolved)
        except (OSError, ValueError, TypeError):
            continue
        if not isinstance(payload, dict):
            continue
        if not financials_annual_matches_ticker(payload, normalized):
            continue
        from value_investor.research.filings import _financials_with_merged_yahoo_cashflow

        merge_sources = resolved.parent if resolved.name == "financials_annual.json" else None
        merged = _financials_with_merged_yahoo_cashflow(payload, sources_dir=merge_sources)
        score = _cashflow_backfill_score(merged)
        if score > best_score:
            best_score = score
            best = merged
        if score >= len(CASHFLOW_METRIC_KEYS):
            break

    return best if best_score >= 0 else None


def supplement_company_metrics_cashflow(
    metrics: Any,
    *,
    financials: dict[str, Any] | None = None,
    ticker: str | None = None,
    output_dir: Path | None = None,
    sources_dir: Path | None = None,
    allow_live_fetch: bool = True,
) -> list[str]:
    """
    Populate ``operating_cashflow`` / ``free_cashflow`` on ``CompanyMetrics`` when fetch left gaps.

    Prefers a supplied ``financials`` payload, then cached ``financials_annual.json``, then
    optionally a live Yahoo annual-statement fetch when ``allow_live_fetch`` is True.
    """
    resolved_ticker = ticker or getattr(metrics, "ticker", None)
    if not resolved_ticker:
        return []

    needs_fallback = any(
        company_metrics_cashflow_field_missing(metrics, key) for key in CASHFLOW_METRIC_KEYS
    )

    if isinstance(financials, dict) and not financials_annual_matches_ticker(
        financials, str(resolved_ticker)
    ):
        financials = None

    from value_investor.research.filings import _pick_financials_for_cashflow_backfill

    payload = _pick_financials_for_cashflow_backfill(
        metrics,
        financials=financials,
        ticker=str(resolved_ticker),
        output_dir=output_dir,
        sources_dir=sources_dir,
    )
    if (
        needs_fallback
        and allow_live_fetch
        and (payload is None or _cashflow_backfill_score(payload) == 0)
    ):
        payload = fetch_annual_financials(str(resolved_ticker))
    if isinstance(payload, dict):
        if not financials_annual_matches_ticker(payload, str(resolved_ticker)):
            payload = None
        else:
            payload = _financials_with_merged_cashflow_metrics(payload)

    metrics_dict = metrics.to_dict() if hasattr(metrics, "to_dict") else dict(metrics)
    filled = apply_cashflow_metrics_fallback(metrics_dict, payload)
    if payload and filled:
        validation = validate_company_metrics_cashflow_against_financials(
            metrics_dict,
            payload,
            ticker=str(resolved_ticker),
        )
        if not validation.get("aligned"):
            logger.debug(
                "Cash-flow backfill validation mismatch for %s: %s",
                resolved_ticker,
                validation.get("mismatches"),
            )
    if not filled:
        return []

    for key in filled:
        if hasattr(metrics, key):
            setattr(metrics, key, metrics_dict[key])

    source_map = getattr(metrics, "data_sources", None)
    if isinstance(source_map, dict):
        for key in filled:
            source_map[key] = "yahoo_financials_annual"

    return filled


def install_fetch_cashflow_fallback() -> None:
    """Patch ``fetch_company_metrics`` to backfill cash-flow fields from cached annual statements."""
    from value_investor.research.filings import (
        install_fetch_cashflow_fallback as filings_install,
    )

    filings_install()


def summarize_yahoo_quarterly_for_snapshot(financials: dict[str, Any]) -> dict[str, Any]:
    """Build compact Yahoo quarterly income/cash-flow rows keyed by period-end labels."""
    quarterly_income = financials.get("quarterly_income") or {}
    quarterly_cashflow = financials.get("quarterly_cashflow") or {}
    cashflow_metrics = financials.get("cashflow_metrics") or {}

    income_periods: list[dict[str, Any]] = []
    for period in _sorted_period_keys(quarterly_income)[:FINANCIAL_QUARTERS]:
        rows = quarterly_income.get(period) or {}
        entry: dict[str, Any] = {
            "period_end": period,
            "period_label": period,
        }
        diluted_eps = _annual_label_value(rows, ["Diluted EPS"])
        basic_eps = _annual_label_value(rows, ["Basic EPS"])
        revenue = _annual_label_value(rows, _INCOME_REVENUE_LABELS)
        if diluted_eps is not None:
            entry["diluted_eps"] = diluted_eps
        if basic_eps is not None:
            entry["basic_eps"] = basic_eps
        if revenue is not None:
            entry["total_revenue"] = revenue
        if len(entry) > 2:
            income_periods.append(entry)

    cashflow_periods: list[dict[str, Any]] = []
    for period in _sorted_period_keys(quarterly_cashflow)[:FINANCIAL_QUARTERS]:
        rows = quarterly_cashflow.get(period) or {}
        entry = {
            "period_end": period,
            "period_label": period,
        }
        ocf = _annual_label_value(rows, _CASHFLOW_LABEL_ALIASES["operating_cashflow"])
        fcf = _annual_label_value(rows, _CASHFLOW_LABEL_ALIASES["free_cashflow"])
        capex = _annual_label_value(rows, _CAPEX_LABELS)
        if ocf is not None:
            entry["operating_cashflow"] = ocf
        if fcf is not None:
            entry["free_cashflow"] = fcf
        if capex is not None:
            entry["capital_expenditure"] = capex
        if len(entry) > 2:
            cashflow_periods.append(entry)

    summary: dict[str, Any] = {}
    if income_periods:
        summary["quarterly_income"] = income_periods
    if cashflow_periods:
        summary["quarterly_cashflow"] = cashflow_periods

    ttm_payload = {
        key: cashflow_metrics[key]
        for key in _TTM_CASHFLOW_METRIC_KEYS
        if cashflow_metrics.get(key) is not None
    }
    if ttm_payload:
        summary["ttm_cashflow"] = ttm_payload
    if cashflow_metrics.get("ttm_cashflow_suppressed"):
        summary["ttm_cashflow_suppressed"] = True
        reason = cashflow_metrics.get("ttm_cashflow_suppressed_reason")
        if reason:
            summary["ttm_cashflow_suppressed_reason"] = reason

    income_source = financials.get("quarterly_income_source")
    if income_source:
        summary["quarterly_income_source"] = income_source
    cashflow_source = financials.get("quarterly_cashflow_source")
    if cashflow_source:
        summary["quarterly_cashflow_source"] = cashflow_source
    return summary


def sync_snapshot_fcf_screen_ttm_verification(
    snapshot: dict[str, Any],
    financials: dict[str, Any],
) -> dict[str, Any]:
    """Mark ``fcf.screen_ttm_unverified`` when Yahoo quarterlies cannot support screen TTM."""
    if not yahoo_quarterly_cashflow_suppressed(financials):
        return snapshot

    from value_investor.scoring.fcf import resolve_screen_ttm_bases, screen_ttm_from_row

    updated = dict(snapshot)
    existing_fcf = updated.get("fcf")
    fcf = dict(existing_fcf) if isinstance(existing_fcf, dict) else {}

    screen_ttm = fcf.get("screen_ttm")
    if screen_ttm is None:
        screen_ttm = screen_ttm_from_row(pd.Series(updated))

    bases = resolve_screen_ttm_bases(
        screen_ttm=screen_ttm,
        financials=financials,
        filing_aligned=fcf.get("filing_aligned"),
        company_adjusted=fcf.get("company_adjusted"),
    )
    if not bases["screen_ttm_unverified"]:
        return snapshot

    if bases["screen_ttm"] is not None:
        fcf["screen_ttm"] = bases["screen_ttm"]
    fcf["screen_ttm_unverified"] = True
    updated["fcf"] = fcf
    return updated


def attach_filing_interim_financials(
    financials: dict[str, Any],
    *,
    filings_dir: Path,
    ticker: str,
    sources_dir: Path,
) -> dict[str, Any]:
    """
    Merge filing-derived interim/trading extracts when Yahoo quarterlies are empty.

    UK half-year reporters (e.g. ITV.L) often have blank yfinance quarterly series;
    statutory H1 bodies still carry FCF, EPS, and ad-revenue cues for overlays.
    """
    from value_investor.research.filings import extract_filing_interim_financials

    updated = dict(financials)
    quarterly_empty = not quarterly_cashflow_has_usable_series(
        updated.get("quarterly_cashflow") or {}
    ) and not quarterly_income_has_usable_series(updated.get("quarterly_income") or {})
    if not quarterly_empty:
        return updated

    filing_interim = extract_filing_interim_financials(
        filings_dir,
        ticker,
        sources_dir=sources_dir,
    )
    if (
        filing_interim.get("interim_highlights")
        or filing_interim.get("trading_update_advertising")
        or filing_interim.get("corporate_actions")
        or filing_interim.get("half_year_comparison")
    ):
        updated["filing_interim_financials"] = filing_interim
        updated["filing_interim_financials_source"] = "filings_bodies"
    return updated


def attach_ch_annual_year_in_numbers(
    financials: dict[str, Any],
    *,
    filings_dir: Path,
    ticker: str,
    sources_dir: Path,
) -> dict[str, Any]:
    """Merge CH annual ``YYYY in numbers`` series when present in filing bodies."""
    from value_investor.research.filings import extract_ch_annual_year_in_numbers

    updated = dict(financials)
    ch_highlights = extract_ch_annual_year_in_numbers(
        filings_dir,
        ticker,
        sources_dir=sources_dir,
    )
    if ch_highlights.get("years"):
        updated["ch_annual_year_in_numbers"] = ch_highlights
        updated["ch_annual_year_in_numbers_source"] = "companies_house_bodies"
    return updated


CMA_CASES_ATOM_URL = "https://www.gov.uk/cma-cases.atom"
CMA_OFCOM_MERGER_MAX_NEWS = 12
CMA_OFCOM_MERGER_NOTE = (
    "CMA/Ofcom merger regulatory colour only — not a substitute for issuer RNS/filings or scoring."
)

# Tickers with a live UK media/regulatory deal where RNS cites CMA/PIIN but filings omit the case file.
CMA_OFCOM_MERGER_DEALS: dict[str, dict[str, Any]] = {
    "ITV.L": {
        "deal_label": "Sky / ITV Media & Entertainment merger",
        "cma_case_slug": "sky-slash-itv-merger-inquiry",
        "cma_atom_keywords": "Sky ITV merger",
        "news_queries": [
            (
                '"ITV plc" (CMA OR Ofcom OR "public interest" OR PIIN) '
                '(Sky OR Comcast OR "Media & Entertainment")'
            ),
            '"Sky" "ITV" merger inquiry CMA',
        ],
    },
}


def resolve_cma_ofcom_merger_deal(ticker: str) -> dict[str, Any] | None:
    """Return static merger-deal config when this ticker has a mapped CMA/Ofcom watch."""
    key = ticker.strip().upper()
    deal = CMA_OFCOM_MERGER_DEALS.get(key)
    return dict(deal) if deal else None


def parse_cma_cases_atom(
    payload: bytes,
    *,
    case_slug: str | None = None,
) -> list[dict[str, Any]]:
    """Parse gov.uk CMA case finder Atom entries."""
    root = ET.fromstring(payload)
    ns = {"atom": "http://www.w3.org/2005/Atom"}
    entries: list[dict[str, Any]] = []
    for entry in root.findall("atom:entry", ns):
        title = _strip_html(entry.findtext("atom:title", default="", namespaces=ns))
        updated_at = entry.findtext("atom:updated", default="", namespaces=ns) or None
        link = ""
        for link_el in entry.findall("atom:link", ns):
            if link_el.get("rel") == "alternate":
                link = str(link_el.get("href") or "")
                break
        slug = ""
        if "/cma-cases/" in link:
            slug = link.rstrip("/").split("/cma-cases/", 1)[-1]
        row = {
            "title": title,
            "url": link,
            "updated_at": updated_at,
            "slug": slug,
        }
        entries.append(row)
    if case_slug:
        for row in entries:
            if row.get("slug") == case_slug:
                return [row]
        lowered = case_slug.replace("-", " ").lower()
        for row in entries:
            title = str(row.get("title") or "").lower()
            if lowered in title.replace("/", " "):
                return [row]
    return entries


def _decode_json_string_fragment(raw: str) -> str:
    try:
        return json.loads(f'"{raw}"')
    except (TypeError, ValueError):
        return raw.replace("\\n", "\n").replace("\\t", "\t").replace('\\"', '"')


def extract_govuk_article_body(html: str) -> str:
    """Best-effort plain text from a gov.uk HTML page (CMA case pages)."""
    match = re.search(r'"articleBody"\s*:\s*"((?:\\.|[^"\\])*)"', html)
    if match:
        body = _decode_json_string_fragment(match.group(1))
        return _strip_html(body)
    match = re.search(
        r'<div[^>]+class="[^"]*govspeak[^"]*"[^>]*>(.*?)</div>',
        html,
        flags=re.DOTALL | re.IGNORECASE,
    )
    if match:
        return _strip_html(match.group(1))
    return _strip_html(html)


def _http_get_bytes(url: str, *, timeout: int = 30) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read()


def fetch_cma_merger_case_document(case_slug: str) -> dict[str, Any] | None:
    """Download the primary CMA merger inquiry case page for a known slug."""
    slug = case_slug.strip().strip("/")
    if not slug:
        return None
    url = f"https://www.gov.uk/cma-cases/{slug}"
    try:
        html = _http_get_bytes(url).decode("utf-8", errors="replace")
    except OSError as exc:
        logger.warning("CMA case fetch failed for %s: %s", slug, exc)
        return None
    body = extract_govuk_article_body(html)
    if len(body) < 80:
        logger.warning("CMA case body thin for %s (%d chars)", slug, len(body))
        return None
    title_match = re.search(r"<title>([^<]+)</title>", html, flags=re.IGNORECASE)
    title = _strip_html(title_match.group(1)) if title_match else slug.replace("-", " ")
    if title.endswith(" - GOV.UK"):
        title = title[: -len(" - GOV.UK")].strip()
    return {
        "source": "cma_gov_uk",
        "kind": "cma_case_page",
        "title": title,
        "url": url,
        "slug": slug,
        "body": body,
    }


def fetch_cma_ofcom_merger_news(
    deal: dict[str, Any],
    *,
    company_name: str,
    ticker: str,
    market: str | None = None,
    max_items: int = CMA_OFCOM_MERGER_MAX_NEWS,
) -> list[dict[str, Any]]:
    """Google News RSS for CMA/Ofcom/PIIN headlines tied to a mapped media deal."""
    from value_investor.research.news_locale import resolve_news_locale

    locale = resolve_news_locale(market, ticker)
    queries = list(deal.get("news_queries") or [])
    keywords = str(deal.get("cma_atom_keywords") or "").strip()
    if keywords:
        queries.append(f"{keywords} CMA")
    articles: list[dict[str, Any]] = []
    per_query = max(2, max_items // max(len(queries), 1))
    for query in queries:
        articles.extend(
            fetch_google_news_rss_query(
                query,
                source_label="cma_ofcom_merger_news",
                max_items=per_query,
                hl=locale["hl"],
                gl=locale["gl"],
                ceid=locale["ceid"],
            )
        )
        if len(articles) >= max_items:
            break
    merged = merge_news_articles(articles)
    return merged[:max_items]


def format_empty_yahoo_quarterly_cashflow_research_prompt(
    financials: dict[str, Any],
) -> str | None:
    """Memo prompt when Yahoo ``quarterly_cashflow`` is empty — screen TTM FCF is unverified."""
    if not yahoo_quarterly_cashflow_suppressed(financials):
        return None
    return (
        "Yahoo `quarterly_cashflow` in `financials_annual.json` is empty — treat screen TTM FCF "
        "as unverified; reconcile against filing-aligned OCF−CapEx and any company-adjusted "
        "bridges before citing TTM cash flow."
    )


def enrich_lse_yahoo_quarterly_cashflow(
    financials: dict[str, Any],
    ticker: str,
) -> dict[str, Any]:
    """
    Backfill ``quarterly_cashflow`` for LSE tickers when Yahoo quarterlies are blank.

    UK listings often omit ``quarterly_cashflow`` attrs while ``get_cashflow(trailing)``
    still exposes TTM OCF/FCF — enough to verify screen TTM against filing bridges.
    """
    if not _is_lse_yahoo_ticker(ticker):
        return financials
    if quarterly_cashflow_has_usable_series(financials.get("quarterly_cashflow") or {}):
        return financials

    stock = yf.Ticker(str(ticker).strip().upper())
    quarterly_df, quarterly_source = _resolve_yahoo_quarterly_cashflow_df(stock, ticker=ticker)
    if quarterly_df is None or quarterly_df.empty or not quarterly_source:
        return financials

    updated = dict(financials)
    updated["quarterly_cashflow"] = _df_periods(
        quarterly_df,
        max_periods=FINANCIAL_QUARTERS,
    )
    updated["quarterly_cashflow_source"] = quarterly_source
    cashflow_metrics = extract_cashflow_metrics_from_annual_financials(updated)
    if cashflow_metrics:
        updated["cashflow_metrics"] = cashflow_metrics
    return updated


def format_cma_ofcom_merger_research_prompt(meta: dict[str, Any]) -> str | None:
    """Memo prompt line pointing researchers at the ingested CMA/Ofcom merger corpus."""
    if str(meta.get("status") or "") != "ok":
        return None
    deal_label = str(meta.get("deal_label") or "UK media merger")
    case = meta.get("cma_case") or {}
    case_title = str(case.get("title") or "").strip()
    case_hint = f" ({case_title})" if case_title else ""
    return (
        f"Live {deal_label}: read `cma_ofcom_merger.json` and text under "
        f"`cma_ofcom_merger/bodies/` for CMA phase timetable / case updates{case_hint}; "
        "cross-check Ofcom/PIIN references in bundled regulatory news — regulatory colour only."
    )


def _merge_research_prompt_lines(snapshot: dict[str, Any], prompt: str) -> dict[str, Any]:
    updated = dict(snapshot)
    existing = [
        str(item).strip() for item in (updated.get("research_prompts") or []) if str(item).strip()
    ]
    if prompt not in existing:
        existing.append(prompt)
    updated["research_prompts"] = existing
    return updated


def enrich_screening_snapshot_cma_ofcom_merger(
    snapshot: dict[str, Any],
    merger_meta: dict[str, Any],
) -> dict[str, Any]:
    """Attach a research_prompt when a CMA/Ofcom merger case file was ingested."""
    prompt = format_cma_ofcom_merger_research_prompt(merger_meta)
    if not prompt:
        return snapshot
    return _merge_research_prompt_lines(snapshot, prompt)


def ingest_cma_ofcom_merger_sources(
    *,
    ticker: str,
    company_name: str,
    sources_dir: Path,
    market: str | None = None,
) -> dict[str, Any]:
    """
    Fetch CMA case page text and CMA/Ofcom-themed news for mapped media-deal tickers.

    Written under ``sources_dir/cma_ofcom_merger.json`` with bodies in
    ``cma_ofcom_merger/bodies/`` for memo prompts — never used for scoring.
    """
    from value_investor.storage import write_json

    deal = resolve_cma_ofcom_merger_deal(ticker)
    if deal is None:
        return {"status": "skipped", "reason": "no_deal_mapping", "ticker": ticker}

    sources_dir.mkdir(parents=True, exist_ok=True)
    bodies_dir = sources_dir / "cma_ofcom_merger" / "bodies"
    bodies_dir.mkdir(parents=True, exist_ok=True)

    payload: dict[str, Any] = {
        "ticker": ticker.strip().upper(),
        "deal_label": deal.get("deal_label"),
        "fetched_at": datetime.now(UTC).isoformat(),
        "note": CMA_OFCOM_MERGER_NOTE,
        "status": "partial",
    }

    case_slug = str(deal.get("cma_case_slug") or "").strip()
    cma_case: dict[str, Any] | None = None
    if case_slug:
        cma_case = fetch_cma_merger_case_document(case_slug)
        if cma_case:
            body_name = f"cma_{case_slug.replace('-', '_')}.txt"
            body_path = bodies_dir / body_name
            body_path.write_text(str(cma_case.get("body") or ""), encoding="utf-8")
            payload["cma_case"] = {
                "title": cma_case.get("title"),
                "url": cma_case.get("url"),
                "slug": case_slug,
                "body_path": f"cma_ofcom_merger/bodies/{body_name}",
                "body_chars": len(str(cma_case.get("body") or "")),
            }

    atom_url = CMA_CASES_ATOM_URL
    keywords = str(deal.get("cma_atom_keywords") or "").strip()
    if keywords:
        atom_url = f"{CMA_CASES_ATOM_URL}?{urllib.parse.urlencode({'keywords': keywords})}"
    atom_entries: list[dict[str, Any]] = []
    try:
        atom_entries = parse_cma_cases_atom(
            _http_get_bytes(atom_url),
            case_slug=case_slug or None,
        )
    except OSError as exc:
        logger.warning("CMA atom fetch failed for %s: %s", ticker, exc)
    except ET.ParseError as exc:
        logger.warning("CMA atom parse failed for %s: %s", ticker, exc)
    if atom_entries:
        payload["cma_atom_matches"] = atom_entries[:5]

    news = fetch_cma_ofcom_merger_news(
        deal,
        company_name=company_name,
        ticker=ticker,
        market=market,
    )
    if news:
        payload["regulatory_news"] = news

    if payload.get("cma_case") or news:
        payload["status"] = "ok"
    else:
        payload["status"] = "empty"
        payload["reason"] = "no_case_body_or_news"

    index_path = sources_dir / "cma_ofcom_merger.json"
    write_json(index_path, payload, compact=True, compress=False)
    payload["index_path"] = str(index_path)
    return payload


def enrich_screening_snapshot_with_yahoo_quarterly(
    snapshot: dict[str, Any],
    financials: dict[str, Any],
) -> dict[str, Any]:
    """Attach period-labelled Yahoo quarterly rows to a screening snapshot dict."""
    updated = dict(snapshot)
    yahoo_quarterly = summarize_yahoo_quarterly_for_snapshot(financials)
    if yahoo_quarterly:
        updated["yahoo_quarterly"] = yahoo_quarterly
    updated = sync_snapshot_fcf_screen_ttm_verification(updated, financials)
    merged_financials = _financials_with_merged_cashflow_metrics(financials)
    apply_cashflow_metrics_fallback(updated, merged_financials)
    _sync_snapshot_cashflow_metrics_block(updated, merged_financials)
    prompt = format_empty_yahoo_quarterly_cashflow_research_prompt(financials)
    if prompt:
        updated = _merge_research_prompt_lines(updated, prompt)
    return updated


def fetch_annual_financials(ticker: str, *, years: int = FINANCIAL_YEARS) -> dict[str, Any]:
    """Pull up to five years of annual statements from yfinance."""
    resolved_ticker = str(ticker).strip().upper()
    stock = yf.Ticker(resolved_ticker)
    quarterly_income_df, quarterly_income_source = _resolve_yahoo_quarterly_income_df(stock)
    quarterly_df, quarterly_source = _resolve_yahoo_quarterly_cashflow_df(
        stock,
        ticker=resolved_ticker,
    )
    annual_cashflow_df = getattr(stock, "cashflow", None)
    if annual_cashflow_df is not None and not annual_cashflow_df.empty:
        annual_cashflow_df = _normalize_yfinance_cashflow_df(annual_cashflow_df)
    payload: dict[str, Any] = {
        "ticker": ticker,
        "fetched_at": datetime.now(UTC).isoformat(),
        "income_statement": _df_years(stock.financials, max_years=years),
        "balance_sheet": _df_years(stock.balance_sheet, max_years=years),
        "cash_flow": _df_years(annual_cashflow_df, max_years=years),
        "quarterly_income": _df_periods(
            quarterly_income_df,
            max_periods=FINANCIAL_QUARTERS,
        ),
        "quarterly_cashflow": _df_periods(
            quarterly_df,
            max_periods=FINANCIAL_QUARTERS,
        ),
    }
    if quarterly_income_source:
        payload["quarterly_income_source"] = quarterly_income_source
    if quarterly_source:
        payload["quarterly_cashflow_source"] = quarterly_source
    cashflow_metrics = dict(extract_cashflow_metrics_from_annual_financials(payload) or {})
    reference = _reference_cashflow_metrics_from_financials(payload)
    for key in CASHFLOW_METRIC_KEYS:
        if reference.get(key) is not None:
            cashflow_metrics[key] = reference[key]
    if cashflow_metrics:
        payload["cashflow_metrics"] = cashflow_metrics
    return payload


def _normalize_yfinance_article(item: dict[str, Any]) -> dict[str, Any] | None:
    content = item.get("content") or {}
    title = content.get("title") or item.get("title")
    if not title:
        return None
    published = content.get("pubDate") or item.get("providerPublishTime")
    if isinstance(published, (int, float)):
        published = datetime.fromtimestamp(published, tz=UTC).isoformat()
    link = None
    for key in ("clickThroughUrl", "canonicalUrl", "previewUrl"):
        url_obj = content.get(key)
        if isinstance(url_obj, dict) and url_obj.get("url"):
            link = url_obj["url"]
            break
    return {
        "id": str(item.get("id") or hashlib.sha1(title.encode()).hexdigest()[:16]),
        "source": "yfinance",
        "title": _strip_html(str(title)),
        "summary": _strip_html(str(content.get("summary") or content.get("description") or "")),
        "published_at": published,
        "url": link,
    }


def fetch_yfinance_news(
    ticker: str, *, max_items: int = YFINANCE_NEWS_MAX_ITEMS
) -> list[dict[str, Any]]:
    stock = yf.Ticker(ticker)
    articles: list[dict[str, Any]] = []
    for item in (stock.news or [])[:max_items]:
        normalized = _normalize_yfinance_article(item)
        if normalized:
            articles.append(normalized)
    return articles


def _parse_rss_date(value: str | None) -> str | None:
    if not value:
        return None
    try:
        return parsedate_to_datetime(value).astimezone(UTC).isoformat()
    except (TypeError, ValueError):
        return value


def fetch_google_news_rss_query(
    query: str,
    *,
    source_label: str = "google_news",
    max_items: int = GOOGLE_NEWS_MAX_ITEMS,
    lookback_days: int = NEWS_LOOKBACK_DAYS,
    hl: str = "en-GB",
    gl: str = "GB",
    ceid: str = "GB:en",
) -> list[dict[str, Any]]:
    """Fetch recent headlines for an arbitrary Google News RSS query."""
    url = (
        "https://news.google.com/rss/search?"
        f"q={urllib.parse.quote(query)}&hl={hl}&gl={gl}&ceid={ceid}"
    )
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            payload = response.read()
    except OSError as exc:
        logger.warning("Google News fetch failed for query %r: %s", query, exc)
        return []

    root = ET.fromstring(payload)
    cutoff = datetime.now(UTC) - timedelta(days=lookback_days)
    articles: list[dict[str, Any]] = []

    for item in root.findall(".//item"):
        title = item.findtext("title")
        if not title:
            continue
        link = item.findtext("link")
        published = _parse_rss_date(item.findtext("pubDate"))
        if published:
            try:
                published_dt = datetime.fromisoformat(published.replace("Z", "+00:00"))
                if published_dt < cutoff:
                    continue
            except ValueError:
                pass
        summary = _strip_html(item.findtext("description") or "")
        article_id = hashlib.sha1(f"{title}|{link}".encode()).hexdigest()[:16]
        articles.append(
            {
                "id": article_id,
                "source": source_label,
                "title": _strip_html(title),
                "summary": summary,
                "published_at": published,
                "url": link,
                "query": query,
            }
        )
        if len(articles) >= max_items:
            break
    return articles


def fetch_google_news_rss(
    company_name: str,
    ticker: str,
    *,
    max_items: int = GOOGLE_NEWS_MAX_ITEMS,
    lookback_days: int = NEWS_LOOKBACK_DAYS,
    market: str | None = None,
) -> list[dict[str, Any]]:
    """Fetch recent headlines from Google News RSS (no API key)."""
    from value_investor.research.news_locale import (
        build_google_news_query,
        resolve_news_locale,
    )

    locale = resolve_news_locale(market, ticker)
    query = build_google_news_query(company_name, ticker, market)
    return fetch_google_news_rss_query(
        query,
        source_label="google_news",
        max_items=max_items,
        lookback_days=lookback_days,
        hl=locale["hl"],
        gl=locale["gl"],
        ceid=locale["ceid"],
    )


def _article_key(article: dict[str, Any]) -> str:
    return str(article.get("id") or article.get("title"))


def merge_news_articles(*groups: list[dict[str, Any]]) -> list[dict[str, Any]]:
    merged: dict[str, dict[str, Any]] = {}
    for group in groups:
        for article in group:
            merged[_article_key(article)] = article
    return sorted(
        merged.values(),
        key=lambda item: item.get("published_at") or "",
        reverse=True,
    )


def filter_news_since(articles: list[dict[str, Any]], since: datetime) -> list[dict[str, Any]]:
    fresh: list[dict[str, Any]] = []
    for article in articles:
        published = article.get("published_at")
        if not published:
            fresh.append(article)
            continue
        try:
            published_dt = datetime.fromisoformat(str(published).replace("Z", "+00:00"))
        except ValueError:
            fresh.append(article)
            continue
        if published_dt >= since:
            fresh.append(article)
    return fresh


def filter_misattributed_news_articles(
    articles: list[dict[str, Any]],
    *,
    company_name: str,
    ticker: str,
    market: str | None = None,
) -> list[dict[str, Any]]:
    """Drop UK news headlines that never mention the issuer EPIC or company name."""
    from value_investor.research.filings import headline_relevant_to_issuer, resolve_filings_regime

    if resolve_filings_regime(market, ticker) != "uk_rns":
        return articles
    kept: list[dict[str, Any]] = []
    for article in articles:
        title = str(article.get("title") or "")
        if headline_relevant_to_issuer(title, company_name, ticker):
            kept.append(article)
    return kept


def ingest_research_sources(
    *,
    ticker: str,
    company_name: str,
    screening_snapshot: dict[str, Any],
    sources_dir: Path,
    since: datetime | None = None,
    include_filings: bool = True,
    market: str | None = None,
    deepen_history: bool = False,
    deadline_monotonic: float | None = None,
) -> dict[str, Any]:
    """
    Download research sources under ``sources_dir``.

    Yahoo annual statements + news remain available for context. Primary
    regulatory filings (UK RNS, US SEC EDGAR, ASX announcements, or Euro
    results discovery) are written under ``filings/`` and kept separate so
    FINANCIAL REVIEW can cite a consistent primary source. Macro context is
    written for memo prompts only — never used for scoring.

    ``deepen_history`` pulls more Companies House accounts years for tickers
    that already triggered memo compilation — forward depth only (does not
    backdate research revisions / PIT overlays).
    """
    sources_dir.mkdir(parents=True, exist_ok=True)

    financials = fetch_annual_financials(ticker)
    financials_path = sources_dir / "financials_annual.json"
    from value_investor.quarterly_history_backfill import (
        load_financials_dict,
        merge_quarterly_history,
    )
    from value_investor.research.xbrl_annual_eps import (
        apply_xbrl_eps_fills,
        load_xbrl_eps_source,
        strip_xbrl_fills,
    )
    from value_investor.storage import read_json, resolve_json_path, write_json
    from value_investor.vendor_row_carry_forward import carry_forward_vendor_rows

    previous_financials = strip_xbrl_fills(load_financials_dict(financials_path))
    financials = carry_forward_vendor_rows(
        previous_financials, merge_quarterly_history(previous_financials, financials)
    )
    financials = apply_xbrl_eps_fills(financials, load_xbrl_eps_source(sources_dir))
    if _cashflow_metrics_need_refresh(financials):
        financials = refresh_financials_cashflow_metrics(financials, sources_dir=sources_dir)
    write_json(financials_path, financials, compact=True, compress=False)

    snapshot_path = sources_dir / "screening_snapshot.json"
    from value_investor.scoring.snapshot import (
        clamp_snapshot_research_verdict_to_memo,
        memo_verdict_from_sources_dir,
    )

    snapshot_payload = enrich_screening_snapshot_with_yahoo_quarterly(
        screening_snapshot,
        financials,
    )
    snapshot_payload = clamp_snapshot_research_verdict_to_memo(
        snapshot_payload,
        memo_verdict_from_sources_dir(sources_dir),
    )
    write_json(
        snapshot_path,
        snapshot_payload,
        compact=True,
        compress=False,
    )

    yf_news = fetch_yfinance_news(ticker)
    google_news = fetch_google_news_rss(company_name, ticker, market=market)
    all_news = merge_news_articles(yf_news, google_news)
    all_news = filter_misattributed_news_articles(
        all_news,
        company_name=company_name,
        ticker=ticker,
        market=market,
    )
    if since is not None:
        new_news = filter_news_since(all_news, since)
    else:
        new_news = all_news

    manifest_path = sources_dir / "news_manifest.json"
    existing_manifest: dict[str, Any] = {"articles": []}
    resolved_manifest = resolve_json_path(manifest_path)
    if resolved_manifest is not None:
        existing_manifest = read_json(resolved_manifest)

    known_ids = {item.get("id") for item in existing_manifest.get("articles", [])}
    combined = list(existing_manifest.get("articles", []))
    for article in all_news:
        if article["id"] not in known_ids:
            combined.append(article)
            known_ids.add(article["id"])

    manifest = {
        "ticker": ticker,
        "updated_at": datetime.now(UTC).isoformat(),
        "articles": sorted(combined, key=lambda item: item.get("published_at") or "", reverse=True),
    }
    write_json(manifest_path, manifest, compact=True, compress=False)

    news_batch = {
        "ticker": ticker,
        "fetched_at": datetime.now(UTC).isoformat(),
        "since": since.isoformat() if since else None,
        "articles": new_news,
    }
    batch_name = f"news_batch_{datetime.now(UTC).strftime('%Y%m%d_%H%M%S')}.json"
    batch_path = sources_dir / batch_name
    write_json(
        batch_path,
        news_batch,
        compact=True,
        compress=False,
    )

    filings_meta: dict[str, Any] = {
        "filings_index_path": None,
        "filings_summary": {
            "total": 0,
            "annual": 0,
            "interim": 0,
            "trading_update": 0,
            "other": 0,
            "with_body": 0,
        },
        "filings_sources": [],
    }
    if include_filings:
        from value_investor.research.filings import ingest_filings

        try:
            filings_meta = ingest_filings(
                ticker=ticker,
                company_name=company_name,
                sources_dir=sources_dir,
                market=market,
                deepen_history=deepen_history,
            )
        except Exception as exc:  # noqa: BLE001 — research should continue without filings
            logger.warning("Filings ingest failed for %s: %s", ticker, exc)
            filings_meta = {
                "filings_index_path": None,
                "filings_summary": {
                    "total": 0,
                    "annual": 0,
                    "interim": 0,
                    "trading_update": 0,
                    "other": 0,
                    "with_body": 0,
                },
                "filings_sources": [],
            }
        else:
            from value_investor.research.filings import (
                refetch_companies_house_filing_bodies,
                resolve_filings_regime,
            )

            regime = resolve_filings_regime(market, ticker)
            # eng-20261024-01: run HKEX direct ingest before IR allowlist refetch so
            # intensive library pins (6618.HK) land bodies before per-ticker deadline.
            if regime == "asia_filings":
                from value_investor.library_ingest_budget import deadline_reached
                from value_investor.research.filings import (
                    ensure_hkex_direct_filings_ingested,
                    ensure_ir_allowlist_direct_filings_ingested,
                )

                if not deadline_reached(deadline_monotonic):
                    hkex_ensure = ensure_hkex_direct_filings_ingested(
                        sources_dir,
                        ticker=ticker,
                        company_name=company_name,
                        market=market,
                        deepen_history=deepen_history,
                    )
                    filings_meta["hkex_ensure"] = hkex_ensure
                    ingest_payload = hkex_ensure.get("ingest") or {}
                    if ingest_payload.get("filings_summary"):
                        filings_meta["filings_summary"] = dict(ingest_payload["filings_summary"])
                    if ingest_payload.get("filings_sources"):
                        filings_meta["filings_sources"] = list(ingest_payload["filings_sources"])
                    if ingest_payload.get("filings_index_path"):
                        filings_meta["filings_index_path"] = ingest_payload["filings_index_path"]
                if not deadline_reached(deadline_monotonic):
                    ir_allowlist_ensure = ensure_ir_allowlist_direct_filings_ingested(
                        sources_dir,
                        ticker=ticker,
                        company_name=company_name,
                        market=market,
                        deepen_history=deepen_history,
                        deadline_monotonic=deadline_monotonic,
                    )
                    filings_meta["ir_allowlist_ensure"] = ir_allowlist_ensure
                    ir_refetch = dict(ir_allowlist_ensure.get("ir_refetch") or {})
                    if ir_refetch:
                        filings_meta["ir_refetch"] = ir_refetch
                    merge_added = int((ir_allowlist_ensure.get("merge") or {}).get("added") or 0)
                    if (
                        int(ir_allowlist_ensure.get("fetched") or 0)
                        or int(ir_refetch.get("fetched") or 0)
                        or merge_added > 0
                    ):
                        index_path = sources_dir / "filings" / "filings_index.json"
                        resolved_index = resolve_json_path(index_path)
                        if resolved_index is not None:
                            try:
                                index_payload = read_json(resolved_index)
                                filings_meta["filings_summary"] = dict(
                                    index_payload.get("summary")
                                    or filings_meta.get("filings_summary")
                                    or {}
                                )
                                filings_meta["filings_sources"] = list(
                                    index_payload.get("sources_used")
                                    or filings_meta.get("filings_sources")
                                    or []
                                )
                            except (OSError, ValueError, TypeError):
                                pass

            if regime == "uk_rns":
                from value_investor.research.companies_house import DEEPEN_MAX_ACCOUNTS
                from value_investor.research.filings import (
                    reconcile_filings_index_body_flags,
                    refetch_uk_primary_filing_bodies,
                    refresh_uk_filing_listings_into_index,
                )

                summary = filings_meta.get("filings_summary") or {}
                listing_refresh: dict[str, Any] = {}
                if deepen_history:
                    listing_refresh = refresh_uk_filing_listings_into_index(
                        sources_dir / "filings",
                        ticker=ticker,
                        company_name=company_name,
                        max_ch_accounts=DEEPEN_MAX_ACCOUNTS,
                    )
                    reconcile_filings_index_body_flags(
                        sources_dir / "filings",
                        company_name=company_name,
                        ticker=ticker,
                    )
                    index_path = sources_dir / "filings" / "filings_index.json"
                    resolved_index = resolve_json_path(index_path)
                    if resolved_index is not None:
                        try:
                            index_payload = read_json(resolved_index)
                            summary = dict(index_payload.get("summary") or summary)
                            filings_meta["filings_summary"] = summary
                            filings_meta["filings_sources"] = list(
                                index_payload.get("sources_used") or []
                            )
                        except (OSError, ValueError, TypeError):
                            pass
                    filings_meta["uk_listing_refresh"] = listing_refresh

                uk_statutory_interim_missing = (
                    int(summary.get("annual") or 0) >= 1
                    and int(summary.get("interim") or 0) == 0
                    and int(summary.get("with_body") or 0) > 0
                )
                needs_body_refetch = (
                    int(summary.get("with_body") or 0) == 0 and int(summary.get("total") or 0) > 0
                ) or int(listing_refresh.get("added") or 0) > 0
                if deepen_history and int(summary.get("total") or 0) > int(
                    summary.get("with_body") or 0
                ):
                    # eng-20261113-02: ITV.L had bodied packs but an indexed Q3 TU gap;
                    # UK primary refetch must run during deepen, not only on zero-body packs.
                    needs_body_refetch = True
                if uk_statutory_interim_missing:
                    needs_body_refetch = True
                if needs_body_refetch:
                    if deepen_history:
                        uk_refetch = refetch_uk_primary_filing_bodies(
                            sources_dir / "filings",
                            ticker=ticker,
                            company_name=company_name,
                            max_bodies=20,
                        )
                        filings_meta["uk_primary_refetch"] = uk_refetch
                    else:
                        uk_refetch = refetch_companies_house_filing_bodies(
                            sources_dir / "filings",
                            max_bodies=12,
                            ticker=ticker,
                            company_name=company_name,
                        )
                        filings_meta["ch_body_refetch"] = uk_refetch
                    if int(uk_refetch.get("fetched") or 0) > 0:
                        index_path = sources_dir / "filings" / "filings_index.json"
                        resolved_index = resolve_json_path(index_path)
                        if resolved_index is not None:
                            try:
                                index_payload = read_json(resolved_index)
                                filings_meta["filings_summary"] = dict(
                                    index_payload.get("summary") or summary
                                )
                                filings_meta["filings_sources"] = list(
                                    index_payload.get("sources_used") or []
                                )
                            except (OSError, ValueError, TypeError):
                                pass

            elif regime in {
                "euro_filings",
                "tsx_announcements",
            }:
                from value_investor.library_ingest_budget import deadline_reached
                from value_investor.research.filings import (
                    ensure_ir_allowlist_direct_filings_ingested,
                    ir_allowlist_direct_eligible,
                    refetch_ir_allowlist_filing_bodies,
                    refetch_residual_filing_bodies,
                )

                summary = filings_meta.get("filings_summary") or {}
                ir_refetch: dict[str, Any] = {}
                residual_refetch: dict[str, Any] = {}
                # eng-20261228-02: smi CFR.SW unmeasured — library gap-closure runs
                # ingest_research_sources before standalone IR refetch; bootstrap builtin
                # Richemont URLs like asia_filings ensure (C6L.SI) so igc pins get attempts.
                if (
                    regime == "euro_filings"
                    and ir_allowlist_direct_eligible(ticker)
                    and int(summary.get("total") or 0) == 0
                    and not deadline_reached(deadline_monotonic)
                ):
                    ir_allowlist_ensure = ensure_ir_allowlist_direct_filings_ingested(
                        sources_dir,
                        ticker=ticker,
                        company_name=company_name,
                        market=market,
                        deepen_history=deepen_history,
                        max_bodies=12,
                        deadline_monotonic=deadline_monotonic,
                    )
                    filings_meta["ir_allowlist_ensure"] = ir_allowlist_ensure
                    if not ir_allowlist_ensure.get("skipped"):
                        ir_refetch = dict(ir_allowlist_ensure.get("ir_refetch") or {})
                if not ir_refetch and not deadline_reached(deadline_monotonic):
                    ir_refetch = refetch_ir_allowlist_filing_bodies(
                        sources_dir / "filings",
                        ticker=ticker,
                        company_name=company_name,
                        max_bodies=12,
                        deadline_monotonic=deadline_monotonic,
                    )
                if not deadline_reached(deadline_monotonic):
                    residual_refetch = refetch_residual_filing_bodies(
                        sources_dir / "filings",
                        ticker=ticker,
                        company_name=company_name,
                        max_bodies=12,
                    )
                filings_meta["ir_refetch"] = ir_refetch
                filings_meta["residual_refetch"] = residual_refetch
                merge_added = int((ir_refetch.get("merge") or {}).get("added") or 0)
                ir_allowlist_ensure_meta = dict(filings_meta.get("ir_allowlist_ensure") or {})
                if not merge_added:
                    merge_added = int(
                        (ir_allowlist_ensure_meta.get("merge") or {}).get("added") or 0
                    )
                if (
                    int(ir_refetch.get("fetched") or 0)
                    or int(ir_allowlist_ensure_meta.get("fetched") or 0)
                    or int(residual_refetch.get("fetched") or 0)
                    or merge_added > 0
                ):
                    index_path = sources_dir / "filings" / "filings_index.json"
                    resolved_index = resolve_json_path(index_path)
                    if resolved_index is not None:
                        try:
                            index_payload = read_json(resolved_index)
                            filings_meta["filings_summary"] = dict(
                                index_payload.get("summary") or summary
                            )
                            filings_meta["filings_sources"] = list(
                                index_payload.get("sources_used") or []
                            )
                        except (OSError, ValueError, TypeError):
                            pass

            from value_investor.library_ingest_budget import deadline_reached
            from value_investor.research.filings import (
                extract_ir_presentation_metrics,
                fetch_filings_ir_allowlist,
                refetch_ir_presentation_sources,
                resolve_filings_regime,
            )

            if fetch_filings_ir_allowlist(ticker):
                summary = filings_meta.get("filings_summary") or {}
                ir_refetch = dict(filings_meta.get("ir_refetch") or {})
                ir_allowlist_ensure = dict(filings_meta.get("ir_allowlist_ensure") or {})
                ensure_attempted = int(
                    ir_allowlist_ensure.get("attempted")
                    or (ir_allowlist_ensure.get("ir_refetch") or {}).get("attempted")
                    or 0
                )
                if (
                    regime not in {"euro_filings", "tsx_announcements"}
                    and not deadline_reached(deadline_monotonic)
                    and ensure_attempted <= 0
                ):
                    ir_refetch = refetch_ir_presentation_sources(
                        sources_dir / "filings",
                        ticker=ticker,
                        company_name=company_name,
                        sources_dir=sources_dir,
                        max_bodies=12,
                        deadline_monotonic=deadline_monotonic,
                    )
                    filings_meta["ir_refetch"] = ir_refetch
                merge_added = int((ir_refetch.get("merge") or {}).get("added") or 0)
                if int(ir_refetch.get("fetched") or 0) or merge_added > 0:
                    index_path = sources_dir / "filings" / "filings_index.json"
                    resolved_index = resolve_json_path(index_path)
                    if resolved_index is not None:
                        try:
                            index_payload = read_json(resolved_index)
                            filings_meta["filings_summary"] = dict(
                                index_payload.get("summary") or summary
                            )
                            filings_meta["filings_sources"] = list(
                                index_payload.get("sources_used") or []
                            )
                        except (OSError, ValueError, TypeError):
                            pass
                metrics_block = dict(ir_refetch.get("ir_presentation_metrics") or {})
                if not metrics_block:
                    metrics = extract_ir_presentation_metrics(
                        sources_dir / "filings",
                        ticker,
                        sources_dir=sources_dir,
                    )
                    metrics_block = {
                        "bridge_count": metrics.get("bridge_count", 0),
                        "segment_split_count": metrics.get("segment_split_count", 0),
                        "lease_maturity_count": metrics.get("lease_maturity_count", 0),
                        "mandatory": metrics.get("mandatory", False),
                    }
                filings_meta["ir_presentation_metrics"] = metrics_block

        if deepen_history:
            from value_investor.research.gap_fill_sources import deepen_thin_filings_if_needed

            filings_summary = filings_meta.get("filings_summary") or {}
            deepen_meta = deepen_thin_filings_if_needed(
                ticker=ticker,
                company_name=company_name,
                sources_dir=sources_dir,
                market=market,
                filings_summary=filings_summary,
            )
            filings_meta["filings_deepen"] = deepen_meta
            if not deepen_meta.get("skipped"):
                # Re-read summary after gap-fill loop may have added bodies.
                index_path = sources_dir / "filings" / "filings_index.json"
                resolved_index = resolve_json_path(index_path)
                if resolved_index is not None:
                    try:
                        index_payload = read_json(resolved_index)
                        filings_meta["filings_summary"] = dict(
                            index_payload.get("summary") or filings_summary
                        )
                        filings_meta["filings_sources"] = list(
                            index_payload.get("sources_used") or []
                        )
                    except (OSError, ValueError, TypeError):
                        pass

        if (
            include_filings
            and int((filings_meta.get("filings_summary") or {}).get("with_body") or 0) > 0
        ):
            financials = attach_filing_interim_financials(
                financials,
                filings_dir=sources_dir / "filings",
                ticker=ticker,
                sources_dir=sources_dir,
            )
            financials = attach_ch_annual_year_in_numbers(
                financials,
                filings_dir=sources_dir / "filings",
                ticker=ticker,
                sources_dir=sources_dir,
            )
            write_json(financials_path, financials, compact=True, compress=False)
            write_json(
                snapshot_path,
                enrich_screening_snapshot_with_yahoo_quarterly(screening_snapshot, financials),
                compact=True,
                compress=False,
            )

    market_s = str(market or "").strip().lower() or None
    macro_meta: dict[str, Any] = {"status": "skipped", "reason": "no_market"}
    if market_s:
        try:
            from value_investor.macro_context import macro_context_for_market

            macro_meta = macro_context_for_market(market_s, refresh_if_missing=False)
            write_json(
                sources_dir / "macro_context.json",
                macro_meta,
                compact=True,
                compress=False,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("Macro context attach failed for %s: %s", ticker, exc)
            macro_meta = {"status": "error", "error": str(exc), "market": market_s}

    cma_ofcom_merger: dict[str, Any] = {"status": "skipped", "reason": "no_deal_mapping"}
    try:
        cma_ofcom_merger = ingest_cma_ofcom_merger_sources(
            ticker=ticker,
            company_name=company_name,
            sources_dir=sources_dir,
            market=market,
        )
    except Exception as exc:  # noqa: BLE001 — research should continue without merger docs
        logger.warning("CMA/Ofcom merger ingest failed for %s: %s", ticker, exc)
        cma_ofcom_merger = {"status": "error", "error": str(exc), "ticker": ticker}
    if str(cma_ofcom_merger.get("status") or "") == "ok":
        snapshot_payload = enrich_screening_snapshot_cma_ofcom_merger(
            enrich_screening_snapshot_with_yahoo_quarterly(screening_snapshot, financials),
            cma_ofcom_merger,
        )
        write_json(snapshot_path, snapshot_payload, compact=True, compress=False)

    written_financials = resolve_json_path(financials_path) or financials_path
    written_snapshot = resolve_json_path(snapshot_path) or snapshot_path
    written_manifest = resolve_json_path(manifest_path) or manifest_path
    written_batch = resolve_json_path(batch_path) or batch_path
    written_macro = resolve_json_path(sources_dir / "macro_context.json")
    written_merger = resolve_json_path(sources_dir / "cma_ofcom_merger.json")

    return {
        "financials_path": str(written_financials),
        "snapshot_path": str(written_snapshot),
        "news_manifest_path": str(written_manifest),
        "news_batch_path": str(written_batch),
        "financial_years": len(financials.get("income_statement", {})),
        "news_total": len(manifest["articles"]),
        "news_new": len(new_news),
        "filings_index_path": filings_meta.get("filings_index_path"),
        "filings_summary": filings_meta.get("filings_summary") or {},
        "filings_sources": filings_meta.get("filings_sources") or [],
        "filings_regime": filings_meta.get("filings_regime"),
        "ir_refetch": filings_meta.get("ir_refetch") or {},
        "ir_presentation_metrics": filings_meta.get("ir_presentation_metrics") or {},
        "macro_context_path": str(written_macro) if written_macro else None,
        "macro_context": macro_meta,
        "cma_ofcom_merger_path": str(written_merger) if written_merger else None,
        "cma_ofcom_merger": cma_ofcom_merger,
        "market": market_s,
    }


def _research_ticker_key(value: Any) -> str:
    return str(value or "").strip().upper()


def _normalized_research_verdict(value: Any) -> str:
    return str(value or "").strip().lower()


def _committed_verdict_map(committed_root: Path) -> dict[str, str]:
    from value_investor.storage import read_json

    verdicts: dict[str, str] = {}
    if not committed_root.is_dir():
        return verdicts
    for path in sorted(committed_root.glob("*/research.json")):
        meta = read_json(path)
        if not isinstance(meta, dict):
            continue
        ticker = _research_ticker_key(meta.get("ticker") or path.parent.name)
        verdict = _normalized_research_verdict(meta.get("research_verdict"))
        if ticker and verdict:
            verdicts[ticker] = verdict
    return verdicts


def _committed_index_verdict_gaps(
    *,
    index_rows: list[dict[str, Any]],
    committed_verdicts: dict[str, str],
) -> list[str]:
    """Committed verdicts missing or stale on ``latest.json`` research[] (eng-20261213-04)."""
    by_ticker = {
        _research_ticker_key(row.get("ticker")): row for row in index_rows if row.get("ticker")
    }
    gaps: list[str] = []
    for ticker in sorted(committed_verdicts):
        committed = committed_verdicts[ticker]
        row = by_ticker.get(ticker)
        if row is None:
            gaps.append(ticker)
            continue
        if _normalized_research_verdict(row.get("research_verdict")) != committed:
            gaps.append(ticker)
    return gaps


def _report_verdict_gaps_in_universe(
    *,
    reports: list[dict[str, Any]],
    committed_verdicts: dict[str, str],
) -> list[str]:
    """In-universe report rows whose overlay verdict lags committed (eng-20261213-04)."""
    gaps: list[str] = []
    for row in reports:
        ticker = _research_ticker_key(row.get("ticker"))
        if not ticker or ticker not in committed_verdicts:
            continue
        committed = committed_verdicts[ticker]
        report_verdict = _normalized_research_verdict(row.get("research_verdict"))
        if report_verdict != committed:
            gaps.append(ticker)
    return sorted(gaps)


def _committed_overlay_index_reconciled_tickers(
    *,
    off_universe: set[str] | list[str],
    index_rows: list[dict[str, Any]],
    committed_verdicts: dict[str, str],
) -> list[str]:
    """Off-universe memos whose verdict is already on ``latest.json`` research[] (eng-20261222-04)."""
    index_by: dict[str, str] = {}
    for row in index_rows:
        ticker = _research_ticker_key(row.get("ticker"))
        if not ticker:
            continue
        verdict = _normalized_research_verdict(row.get("research_verdict"))
        if verdict:
            index_by[ticker] = verdict
    reconciled: list[str] = []
    for ticker in sorted(off_universe):
        committed = committed_verdicts.get(ticker)
        if not committed:
            continue
        if index_by.get(ticker) == committed:
            reconciled.append(ticker)
    return reconciled


def _effective_committed_wired_tickers(
    *,
    wired_tickers: set[str],
    report_tickers: set[str],
    index_rows: list[dict[str, Any]],
    committed_verdicts: dict[str, str],
) -> set[str]:
    """reports[] wired verdicts plus off-universe names carried on the research[] overlay index."""
    effective = set(wired_tickers)
    off_universe = set(committed_verdicts) - report_tickers
    effective.update(
        _committed_overlay_index_reconciled_tickers(
            off_universe=off_universe,
            index_rows=index_rows,
            committed_verdicts=committed_verdicts,
        )
    )
    return effective


def wired_missing_committed_verdicts_apply_layer(
    *,
    verdict_tickers: set[str],
    wired_tickers: set[str],
    report_tickers: set[str],
    index_rows: list[dict[str, Any]],
    committed_verdicts: dict[str, str],
) -> int:
    """
    Apply-layer ``wired_missing_committed_verdicts`` for ingest CI and publish reconcile.

    Unlike ``system_gap_analysis`` reports-only wiring, off-universe committed verdicts
    count as wired when ``research[]`` carries the same verdict (PINE.L / VTY.L-style).
    """
    effective = _effective_committed_wired_tickers(
        wired_tickers=wired_tickers,
        report_tickers=report_tickers,
        index_rows=index_rows,
        committed_verdicts=committed_verdicts,
    )
    return len(verdict_tickers - effective)


def load_committed_overlay_publish_inputs(
    *,
    data_dir: Path,
    latest_path: Path | None = None,
    committed_root: Path | None = None,
) -> dict[str, Any]:
    """Read committed memos and publish layers for overlay cohesion (eng-20261227-02)."""
    from value_investor.storage import read_json

    data_dir = Path(data_dir)
    latest_path = Path(latest_path or data_dir / "latest.json")
    committed_root = Path(committed_root or data_dir / "research")

    reports: list[dict[str, Any]] = []
    index_rows: list[dict[str, Any]] = []
    if latest_path.is_file():
        payload = read_json(latest_path)
        if isinstance(payload, dict):
            reports = [row for row in (payload.get("reports") or []) if isinstance(row, dict)]
            index_rows = [row for row in (payload.get("research") or []) if isinstance(row, dict)]

    report_tickers = {
        _research_ticker_key(row.get("ticker")) for row in reports if row.get("ticker")
    }
    wired_tickers = {
        _research_ticker_key(row.get("ticker"))
        for row in reports
        if row.get("ticker") and str(row.get("research_verdict") or "").strip()
    }
    committed_verdicts = _committed_verdict_map(committed_root)
    verdict_tickers = {ticker for ticker, verdict in committed_verdicts.items() if verdict}
    return {
        "reports": reports,
        "index_rows": index_rows,
        "report_tickers": report_tickers,
        "wired_tickers": wired_tickers,
        "committed_verdicts": committed_verdicts,
        "verdict_tickers": verdict_tickers,
    }


def trace_committed_overlay_publish_gaps(
    *,
    reports: list[dict[str, Any]],
    index_rows: list[dict[str, Any]],
    verdict_tickers: set[str],
    wired_tickers: set[str],
    report_tickers: set[str],
    committed_verdicts: dict[str, str],
) -> list[dict[str, Any]]:
    """
    Trace committed memo verdicts missing on ``reports[]`` to their publish path.

    Returns one row per ticker in ``verdict_tickers - wired_tickers`` with the reconcile
    hook ingest-improvement uses (overlay refresh vs research[] index merge).
    """
    effective_wired = _effective_committed_wired_tickers(
        wired_tickers=wired_tickers,
        report_tickers=report_tickers,
        index_rows=index_rows,
        committed_verdicts=committed_verdicts,
    )
    index_by: dict[str, str] = {}
    for row in index_rows:
        ticker = _research_ticker_key(row.get("ticker"))
        if not ticker:
            continue
        verdict = _normalized_research_verdict(row.get("research_verdict"))
        if verdict:
            index_by[ticker] = verdict
    report_signal: dict[str, str] = {}
    for row in reports:
        ticker = _research_ticker_key(row.get("ticker"))
        if ticker:
            report_signal[ticker] = str(row.get("signal") or "").strip().lower()

    traces: list[dict[str, Any]] = []
    for ticker in sorted(verdict_tickers - wired_tickers):
        committed = committed_verdicts.get(ticker, "")
        in_universe = ticker in report_tickers
        index_verdict = index_by.get(ticker, "")
        apply_reconciled = ticker in effective_wired
        if in_universe:
            publish_path = "reports_overlay"
            reconcile = "reconcile_committed_research_overlay"
        elif index_verdict == committed and committed:
            publish_path = "research_index_overlay"
            reconcile = "none" if apply_reconciled else "reconcile_committed_overlay_index"
        else:
            publish_path = "missing"
            reconcile = "reconcile_committed_research_publish"
        traces.append(
            {
                "ticker": ticker,
                "committed_verdict": committed,
                "in_universe": in_universe,
                "signal": report_signal.get(ticker, ""),
                "index_verdict": index_verdict,
                "publish_path": publish_path,
                "apply_layer_reconciled": apply_reconciled,
                "reconcile": reconcile,
            }
        )
    return traces


def overlay_cohesion_ci_violations(metrics: dict[str, Any]) -> list[str]:
    """Human-readable failures for committed_data pytest (buy-tier / strong_buy wiring)."""
    issues: list[str] = []
    unreconciled = list(metrics.get("wired_missing_committed_verdicts_unreconciled") or [])
    if unreconciled:
        sample = ", ".join(unreconciled[:8])
        suffix = f" (+{len(unreconciled) - 8} more)" if len(unreconciled) > 8 else ""
        issues.append(
            f"apply-layer still missing {len(unreconciled)} committed verdict(s): {sample}{suffix}"
        )
    for ticker in metrics.get("buy_tier_unwired_with_committed_verdict") or []:
        issues.append(f"buy-tier {ticker} has committed verdict not wired on reports[]")
    for ticker in metrics.get("strong_buy_unwired_with_committed_verdict") or []:
        issues.append(f"strong_buy {ticker} has committed verdict not wired on reports[]")
    drift = list(metrics.get("report_verdict_drift_in_universe") or [])
    if drift:
        sample = ", ".join(drift[:8])
        issues.append(f"memo↔reports verdict drift in universe: {sample}")
    return issues


def research_index_cohesion_metrics(
    *,
    data_dir: Path,
    latest_path: Path | None = None,
    committed_root: Path | None = None,
) -> dict[str, Any]:
    """
    Compare ``latest.json`` research[] against committed ``research.json`` verdicts.

    Mirrors the publish-layer counts in ``system_gap_analysis`` so ingest CI can
    fail when committed memos with verdicts are absent from the dashboard index.
    """
    from value_investor.storage import read_json

    data_dir = Path(data_dir)
    latest_path = Path(latest_path or data_dir / "latest.json")
    committed_root = Path(committed_root or data_dir / "research")

    index_rows: list[dict[str, Any]] = []
    if latest_path.is_file():
        payload = read_json(latest_path)
        if isinstance(payload, dict):
            index_rows = [row for row in (payload.get("research") or []) if isinstance(row, dict)]

    index_tickers = {
        _research_ticker_key(row.get("ticker")) for row in index_rows if row.get("ticker")
    }
    indexed_verdict_count = sum(
        1 for row in index_rows if str(row.get("research_verdict") or "").strip()
    )

    committed_rows: list[dict[str, Any]] = []
    if committed_root.is_dir():
        for path in sorted(committed_root.glob("*/research.json")):
            meta = read_json(path)
            if not isinstance(meta, dict):
                continue
            ticker = _research_ticker_key(meta.get("ticker") or path.parent.name)
            verdict = str(meta.get("research_verdict") or "").strip()
            committed_rows.append({"ticker": ticker, "verdict": verdict, "path": path})

    verdict_tickers = {row["ticker"] for row in committed_rows if row["verdict"]}
    committed_verdicts = {
        row["ticker"]: _normalized_research_verdict(row["verdict"])
        for row in committed_rows
        if row["verdict"]
    }
    committed_not_indexed = _committed_index_verdict_gaps(
        index_rows=index_rows,
        committed_verdicts=committed_verdicts,
    )
    index_absent = sorted(verdict_tickers - index_tickers)
    counts_match = indexed_verdict_count == len(verdict_tickers)

    return {
        "research_index_count": len(index_rows),
        "indexed_verdict_count": indexed_verdict_count,
        "committed_count": len(committed_rows),
        "committed_with_verdict": len(verdict_tickers),
        "index_missing_committed_verdicts": len(committed_not_indexed),
        "committed_not_indexed": committed_not_indexed,
        "committed_not_indexed_sample": committed_not_indexed[:12],
        "index_absent_committed_verdicts": index_absent,
        "counts_match": counts_match,
        "cohesive": not committed_not_indexed and counts_match and len(verdict_tickers) > 0,
    }


def _committed_research_dir(committed_root: Path, ticker: str) -> Path | None:
    key = _research_ticker_key(ticker)
    direct = committed_root / key
    if (direct / "research.json").is_file():
        return direct
    for path in committed_root.iterdir():
        if path.is_dir() and _research_ticker_key(path.name) == key:
            if (path / "research.json").is_file():
                return path
    return None


def _resolve_committed_research_markdown(
    *,
    tree: Path,
    ticker: str,
    meta: dict[str, Any] | None = None,
    output_dir: Path | None = None,
) -> Path | None:
    """Locate memo markdown for index reconcile (committed tree, research_path, or output/)."""
    committed_md = tree / "research.md"
    if committed_md.is_file():
        return committed_md
    if meta:
        raw = str(meta.get("research_path") or "").strip()
        if raw:
            candidates = [Path(raw)]
            if output_dir is not None and raw.replace("\\", "/").startswith("output/"):
                rel = raw.replace("\\", "/")[len("output/") :]
                candidates.append(Path(output_dir) / rel)
            for hinted in candidates:
                if hinted.is_file():
                    return hinted
    if output_dir is not None:
        staged = Path(output_dir) / "research" / _research_ticker_key(ticker) / "research.md"
        if staged.is_file():
            return staged
    return None


def reconcile_committed_research_index(
    *,
    data_dir: Path,
    dest_dir: Path = Path("docs"),
    latest_path: Path | None = None,
    committed_root: Path | None = None,
    output_dir: Path | None = None,
    tickers: list[str] | None = None,
) -> dict[str, Any]:
    """
    Union committed memo metadata into ``latest.json`` research[] when publish lagged.

    Used after Sunday research for names like ENQ.L that landed in
    ``docs/data/research`` before the dashboard index was merged.
    """
    from value_investor.publish import _research_index_entry, _slug_ticker
    from value_investor.storage import read_json, write_json

    data_dir = Path(data_dir)
    dest_dir = Path(dest_dir)
    latest_path = Path(latest_path or data_dir / "latest.json")
    committed_root = Path(committed_root or data_dir / "research")
    metrics = research_index_cohesion_metrics(
        data_dir=data_dir,
        latest_path=latest_path,
        committed_root=committed_root,
    )

    if not latest_path.is_file():
        return {**metrics, "error": f"missing {latest_path}", "reconciled": []}

    payload = read_json(latest_path)
    if not isinstance(payload, dict):
        return {**metrics, "error": "latest.json is not an object", "reconciled": []}

    missing = list(metrics.get("committed_not_indexed") or [])
    if tickers:
        wanted = {_research_ticker_key(t) for t in tickers if str(t).strip()}
        missing = [t for t in missing if t in wanted]

    by_ticker = {
        _research_ticker_key(row.get("ticker")): row
        for row in (payload.get("research") or [])
        if isinstance(row, dict) and row.get("ticker")
    }
    memo_dir = dest_dir / "research"
    memo_dir.mkdir(parents=True, exist_ok=True)
    reconciled: list[str] = []

    for ticker in missing:
        tree = _committed_research_dir(committed_root, ticker)
        if tree is None:
            continue
        meta_path = tree / "research.json"
        meta = read_json(meta_path)
        if not isinstance(meta, dict):
            continue
        if not str(meta.get("research_verdict") or "").strip():
            continue
        md_src = _resolve_committed_research_markdown(
            tree=tree,
            ticker=ticker,
            meta=meta,
            output_dir=output_dir or Path("output"),
        )
        slug = _slug_ticker(ticker)
        memo_dest = memo_dir / f"{slug}.md"
        if md_src is not None and md_src.is_file() and not memo_dest.exists():
            shutil.copy2(md_src, memo_dest)
        by_ticker[ticker] = _research_index_entry(
            str(meta.get("ticker") or ticker),
            meta,
            f"research/{slug}.md",
        )
        reconciled.append(ticker)

    if reconciled:
        payload["research"] = sorted(
            by_ticker.values(),
            key=lambda item: str(item.get("name") or ""),
        )
        payload["generated_at"] = datetime.now(UTC).isoformat()
        write_json(latest_path, payload, compact=True, compress=False)

    after = research_index_cohesion_metrics(
        data_dir=data_dir,
        latest_path=latest_path,
        committed_root=committed_root,
    )
    return {
        **after,
        "reconciled": reconciled,
        "reconciled_count": len(reconciled),
    }


_BUY_TIER_SIGNALS = frozenset({"strong_buy", "buy"})
_STRONG_BUY_SIGNAL = "strong_buy"


def research_overlay_cohesion_metrics(
    *,
    data_dir: Path,
    latest_path: Path | None = None,
    committed_root: Path | None = None,
) -> dict[str, Any]:
    """
    Compare committed memo verdicts against ``latest.json`` report overlay fields.

    Mirrors the apply-layer counts in ``system_gap_analysis``. Committed names
    that dropped out of the current screen universe are tracked separately — they
    cannot receive ``research_verdict`` on ``reports[]`` until the name re-enters.
    """
    data_dir = Path(data_dir)
    latest_path = Path(latest_path or data_dir / "latest.json")
    committed_root = Path(committed_root or data_dir / "research")

    loaded = load_committed_overlay_publish_inputs(
        data_dir=data_dir,
        latest_path=latest_path,
        committed_root=committed_root,
    )
    reports = loaded["reports"]
    index_rows = loaded["index_rows"]
    report_tickers = loaded["report_tickers"]
    wired_tickers = loaded["wired_tickers"]
    committed_verdicts = loaded["committed_verdicts"]
    verdict_tickers = loaded["verdict_tickers"]

    buy_tier = [
        row for row in reports if str(row.get("signal") or "").strip().lower() in _BUY_TIER_SIGNALS
    ]
    strong_buy = [
        row for row in reports if str(row.get("signal") or "").strip().lower() == _STRONG_BUY_SIGNAL
    ]
    buy_tier_wired = [row for row in buy_tier if str(row.get("research_verdict") or "").strip()]
    strong_buy_wired = [row for row in strong_buy if str(row.get("research_verdict") or "").strip()]
    buy_tier_unwired = [
        _research_ticker_key(row.get("ticker"))
        for row in buy_tier
        if not str(row.get("research_verdict") or "").strip()
    ]
    strong_buy_unwired = [
        _research_ticker_key(row.get("ticker"))
        for row in strong_buy
        if not str(row.get("research_verdict") or "").strip()
    ]
    in_universe = verdict_tickers & report_tickers
    off_universe = sorted(verdict_tickers - report_tickers)
    committed_not_wired_in_universe = sorted(in_universe - wired_tickers)
    report_verdict_drift_in_universe = _report_verdict_gaps_in_universe(
        reports=reports,
        committed_verdicts=committed_verdicts,
    )
    buy_unwired_with_committed = [
        ticker for ticker in buy_tier_unwired if ticker in verdict_tickers
    ]
    strong_buy_unwired_with_committed = [
        ticker for ticker in strong_buy_unwired if ticker in verdict_tickers
    ]
    committed_overlay_index_reconciled = _committed_overlay_index_reconciled_tickers(
        off_universe=off_universe,
        index_rows=index_rows,
        committed_verdicts=committed_verdicts,
    )
    wired_missing_on_reports_only = sorted(verdict_tickers - wired_tickers)
    wired_missing_apply_layer = wired_missing_committed_verdicts_apply_layer(
        verdict_tickers=verdict_tickers,
        wired_tickers=wired_tickers,
        report_tickers=report_tickers,
        index_rows=index_rows,
        committed_verdicts=committed_verdicts,
    )
    effective_wired = _effective_committed_wired_tickers(
        wired_tickers=wired_tickers,
        report_tickers=report_tickers,
        index_rows=index_rows,
        committed_verdicts=committed_verdicts,
    )
    wired_missing_unreconciled = sorted(verdict_tickers - effective_wired)
    publish_trace = trace_committed_overlay_publish_gaps(
        reports=reports,
        index_rows=index_rows,
        verdict_tickers=verdict_tickers,
        wired_tickers=wired_tickers,
        report_tickers=report_tickers,
        committed_verdicts=committed_verdicts,
    )

    return {
        "buy_tier_count": len(buy_tier),
        "buy_tier_wired_count": len(buy_tier_wired),
        "strong_buy_count": len(strong_buy),
        "strong_buy_wired_count": len(strong_buy_wired),
        "wired_verdict_count": len(wired_tickers),
        "committed_with_verdict": len(verdict_tickers),
        "committed_in_universe": len(in_universe),
        "off_universe_committed_verdicts": off_universe,
        "off_universe_committed_count": len(off_universe),
        "committed_overlay_index_reconciled": committed_overlay_index_reconciled,
        "wired_missing_committed_verdicts_on_reports": len(wired_missing_on_reports_only),
        "wired_missing_committed_verdicts_apply_layer": wired_missing_apply_layer,
        "committed_not_wired_in_universe": committed_not_wired_in_universe,
        "report_verdict_drift_in_universe": report_verdict_drift_in_universe,
        "wired_missing_committed_verdicts_in_universe": len(committed_not_wired_in_universe),
        # In-universe names must bind on reports[]; off-universe uses research[] overlay index.
        "wired_missing_committed_verdicts": wired_missing_apply_layer,
        "wired_missing_committed_verdicts_unreconciled": wired_missing_unreconciled,
        "committed_overlay_publish_trace": publish_trace,
        "buy_tier_unwired_with_committed_verdict": buy_unwired_with_committed,
        "strong_buy_unwired_with_committed_verdict": strong_buy_unwired_with_committed,
        "cohesive": (
            wired_missing_apply_layer == 0
            and not wired_missing_unreconciled
            and not report_verdict_drift_in_universe
            and not buy_unwired_with_committed
            and not strong_buy_unwired_with_committed
        ),
    }


def reconcile_committed_research_overlay(
    *,
    data_dir: Path,
    latest_path: Path | None = None,
    committed_root: Path | None = None,
    output_dir: Path | None = None,
    tickers: list[str] | None = None,
) -> dict[str, Any]:
    """
    Re-apply committed memo verdicts onto ``latest.json`` reports when publish lagged.

    Pairs with ``reconcile_committed_research_index`` so ingest-improvement closes
    both the dashboard ``research[]`` index and the screen overlay on ``reports[]``.
    """
    from value_investor.research.overlay_refresh import refresh_dashboard_bundle

    data_dir = Path(data_dir)
    latest_path = Path(latest_path or data_dir / "latest.json")
    committed_root = Path(committed_root or data_dir / "research")
    output_dir = Path(output_dir or Path("output"))

    before = research_overlay_cohesion_metrics(
        data_dir=data_dir,
        latest_path=latest_path,
        committed_root=committed_root,
    )
    unwired = list(before.get("committed_not_wired_in_universe") or [])
    drift = list(before.get("report_verdict_drift_in_universe") or [])
    overlay_targets = sorted(set(unwired) | set(drift))
    if tickers:
        wanted = {_research_ticker_key(t) for t in tickers if str(t).strip()}
        overlay_targets = [t for t in overlay_targets if t in wanted]

    refreshed = False
    documents_applied = 0
    if overlay_targets and latest_path.is_file():
        documents_applied = refresh_dashboard_bundle(
            latest_path,
            output_dir=output_dir,
            committed_dir=committed_root,
        )
        refreshed = True

    after = research_overlay_cohesion_metrics(
        data_dir=data_dir,
        latest_path=latest_path,
        committed_root=committed_root,
    )
    return {
        **after,
        "refreshed": refreshed,
        "documents_applied": documents_applied,
        "overlay_targets": overlay_targets,
    }


def research_publish_triangle_metrics(
    *,
    data_dir: Path,
    latest_path: Path | None = None,
    committed_root: Path | None = None,
) -> dict[str, Any]:
    """
    Committed store vs ``research[]`` index vs ``reports[]`` overlay (eng-20261213-04).
    """
    data_dir = Path(data_dir)
    latest_path = Path(latest_path or data_dir / "latest.json")
    committed_root = Path(committed_root or data_dir / "research")

    index_metrics = research_index_cohesion_metrics(
        data_dir=data_dir,
        latest_path=latest_path,
        committed_root=committed_root,
    )
    overlay_metrics = research_overlay_cohesion_metrics(
        data_dir=data_dir,
        latest_path=latest_path,
        committed_root=committed_root,
    )
    index_report_drift: list[str] = []
    if latest_path.is_file():
        from value_investor.storage import read_json

        payload = read_json(latest_path)
        if isinstance(payload, dict):
            index_by = {
                _research_ticker_key(row.get("ticker")): _normalized_research_verdict(
                    row.get("research_verdict")
                )
                for row in (payload.get("research") or [])
                if isinstance(row, dict) and row.get("ticker")
            }
            for row in payload.get("reports") or []:
                if not isinstance(row, dict):
                    continue
                ticker = _research_ticker_key(row.get("ticker"))
                if not ticker:
                    continue
                index_v = index_by.get(ticker)
                report_v = _normalized_research_verdict(row.get("research_verdict"))
                if index_v and report_v and index_v != report_v:
                    index_report_drift.append(ticker)
            index_report_drift = sorted(set(index_report_drift))

    cohesive = (
        index_metrics.get("cohesive") is True
        and overlay_metrics.get("cohesive") is True
        and not index_report_drift
    )
    return {
        "cohesive": cohesive,
        "index": index_metrics,
        "overlay": overlay_metrics,
        "index_report_verdict_drift": index_report_drift,
    }


def reconcile_committed_overlay_index(
    *,
    data_dir: Path,
    dest_dir: Path = Path("docs"),
    latest_path: Path | None = None,
    committed_root: Path | None = None,
    output_dir: Path | None = None,
) -> dict[str, Any]:
    """
    Index off-universe committed verdicts on ``research[]`` when publish lagged (eng-20261222-04).

    Names that dropped off the screen universe cannot take ``research_verdict`` on ``reports[]``;
    ingest-improvement merges them into the dashboard research overlay index instead.
    """
    data_dir = Path(data_dir)
    latest_path = Path(latest_path or data_dir / "latest.json")
    committed_root = Path(committed_root or data_dir / "research")

    overlay_before = research_overlay_cohesion_metrics(
        data_dir=data_dir,
        latest_path=latest_path,
        committed_root=committed_root,
    )
    index_before = research_index_cohesion_metrics(
        data_dir=data_dir,
        latest_path=latest_path,
        committed_root=committed_root,
    )
    off_universe = set(overlay_before.get("off_universe_committed_verdicts") or [])
    missing_index = set(index_before.get("committed_not_indexed") or [])
    targets = sorted(off_universe & missing_index)
    if not targets:
        return {
            **overlay_before,
            "reconciled": [],
            "reconciled_count": 0,
            "overlay_index_targets": [],
        }

    index_result = reconcile_committed_research_index(
        data_dir=data_dir,
        dest_dir=dest_dir,
        latest_path=latest_path,
        committed_root=committed_root,
        output_dir=output_dir,
        tickers=targets,
    )
    overlay_after = research_overlay_cohesion_metrics(
        data_dir=data_dir,
        latest_path=latest_path,
        committed_root=committed_root,
    )
    return {
        **overlay_after,
        "reconciled": index_result.get("reconciled") or [],
        "reconciled_count": index_result.get("reconciled_count") or 0,
        "overlay_index_targets": targets,
    }


def reconcile_committed_research_publish(
    *,
    data_dir: Path,
    dest_dir: Path = Path("docs"),
    latest_path: Path | None = None,
    committed_root: Path | None = None,
    output_dir: Path | None = None,
    tickers: list[str] | None = None,
    overlay_tickers: list[str] | None = None,
) -> dict[str, Any]:
    """
    Union index gaps and refresh report overlay for committed verdicts.

    ``tickers`` scopes index reconciliation. ``overlay_tickers`` scopes overlay
    refresh; ``None`` (default) refreshes every in-universe committed-not-wired name.
    """
    data_dir = Path(data_dir)
    latest_path = Path(latest_path or data_dir / "latest.json")
    committed_root = Path(committed_root or data_dir / "research")

    index = reconcile_committed_research_index(
        data_dir=data_dir,
        dest_dir=dest_dir,
        latest_path=latest_path,
        committed_root=committed_root,
        output_dir=output_dir,
        tickers=tickers,
    )
    overlay_index = reconcile_committed_overlay_index(
        data_dir=data_dir,
        dest_dir=dest_dir,
        latest_path=latest_path,
        committed_root=committed_root,
        output_dir=output_dir,
    )
    overlay = reconcile_committed_research_overlay(
        data_dir=data_dir,
        latest_path=latest_path,
        committed_root=committed_root,
        output_dir=output_dir,
        tickers=overlay_tickers,
    )
    from value_investor.scoring.snapshot import sync_committed_research_verdict_snapshots

    reconcile_scope = tickers or overlay_tickers
    snapshot_healed = sync_committed_research_verdict_snapshots(
        committed_root=committed_root,
        tickers=reconcile_scope,
    )
    return {
        "overlay_index": overlay_index,
        "index": index,
        "overlay": overlay,
        "snapshot_verdict_healed": snapshot_healed,
    }


install_fetch_cashflow_fallback()

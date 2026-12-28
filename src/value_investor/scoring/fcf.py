"""Canonical free-cash-flow reconciliation for screening and snapshots."""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Any

import pandas as pd

from value_investor.storage import read_json, resolve_json_path

_CAPEX_LABELS = [
    "Capital Expenditure",
    "Capital Expenditures",
    "Purchase Of PPE",
    "Purchase Of Property Plant And Equipment",
]

_OPERATING_CASHFLOW_LABELS = [
    "Operating Cash Flow",
    "Cash Flow From Continuing Operating Activities",
    "Total Cash From Operating Activities",
    "Cash from Operating Activities",
]

_FREE_CASHFLOW_LABELS = [
    "Free Cash Flow",
]

_ADJUSTED_EARNINGS_LABELS = [
    "Normalized Income",
    "Normalized Net Income",
]

_BASIC_EPS_LABELS = [
    "Basic EPS",
]

_DILUTED_EPS_LABELS = [
    "Diluted EPS",
]

EARNINGS_GROWTH_SOURCE_FILING_ADJUSTED = "filing_adjusted_eps"
EARNINGS_GROWTH_SOURCE_FILING_BASIC = "filing_basic_eps"
EARNINGS_GROWTH_SOURCE_FILING_DILUTED = "filing_diluted_eps"
EARNINGS_GROWTH_SOURCE_YAHOO_SCREEN_TTM = "yahoo_screen_ttm"
EARNINGS_GROWTH_SOURCE_YAHOO_STATUTORY = "yahoo_statutory"

_REVENUE_LABELS = [
    "Total Revenue",
    "Operating Revenue",
    "Revenue",
]

_DIVIDENDS_PAID_LABELS = [
    "Cash Dividends Paid",
    "Common Stock Dividend Paid",
]

_INTERIM_DIVIDEND_CUT_RES = (
    re.compile(
        r"interim dividend\b.{0,120}?\(\s*[−-]\s*([\d.]+)\s*%\s*\)",
        re.IGNORECASE,
    ),
    re.compile(
        r"interim dividend\b.{0,120}?(?:decrease|decline|cut|reduced)\b.{0,80}?"
        r"(?:by\s+)?([\d.]+)\s*%",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:cut|reduced)\s+(?:the\s+)?interim dividend\b.{0,80}?([\d.]+)\s*%",
        re.IGNORECASE,
    ),
)

_INTERIM_EPS_DECLINE_RES = (
    re.compile(
        r"(?:diluted|basic|adjusted)?\s*earnings per share\b.{0,200}?"
        r"(?:decline|decrease|down)\s+of\s+([\d.]+)\s*%",
        re.IGNORECASE,
    ),
    re.compile(
        r"\beps\b.{0,120}?(?:decline|decrease|down)\s+of\s+([\d.]+)\s*%",
        re.IGNORECASE,
    ),
)

_ADJUSTED_EPS_GROWTH_RES = (
    re.compile(
        r"adjusted\s+eps\s+\+?\s*([\d.]+)\s*%",
        re.IGNORECASE,
    ),
    re.compile(
        r"adjusted\s+eps\s+increased\s+by\s+([\d.]+)\s*%",
        re.IGNORECASE,
    ),
    re.compile(
        r"([\d.]+)\s*%\s+growth\s+in\s+adjusted\s+eps",
        re.IGNORECASE,
    ),
    re.compile(
        r"growth\s+in\s+adjusted\s+eps[^.\n]{0,80}?([\d.]+)\s*%",
        re.IGNORECASE,
    ),
    re.compile(
        r"adjusted\s+earnings\s+per\s+share\s+[\d.]+\s*p?\s+[\d.]+\s+p?\s+([\d.]+)\s*%",
        re.IGNORECASE,
    ),
)

_ADJUSTED_EPS_DECLINE_RES = (
    re.compile(
        r"adjusted\s+eps[\s\S]{0,120}?down\s+([\d.]+)\s*%",
        re.IGNORECASE,
    ),
    re.compile(
        r"adjusted\s+eps\s+decreased\s+by\s+([\d.]+)\s*%",
        re.IGNORECASE,
    ),
    re.compile(
        r"adjusted\s+eps\s+was\s+down\s+([\d.]+)\s*%",
        re.IGNORECASE,
    ),
    re.compile(
        r"adjusted\s+eps\s+-([\d.]+)\s*%",
        re.IGNORECASE,
    ),
    re.compile(
        r"adjusted\s+eps\s+[\d.]+\s*p?\s+[\d.]+\s+p?\s+\((\d+)\)",
        re.IGNORECASE,
    ),
)

_GROSS_OPERATING_CASHFLOW_RES = (
    re.compile(
        r"Cash generated\s+from operations\s+[£$€]?\s*([\d,.]+)\s*m\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"Cash generated from operations\s+[£$€]?\s*([\d,.]+)\s*m\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"Cash generated from operations\s+([\d,]+)\s+[\d,]",
        re.IGNORECASE,
    ),
)

_FILING_METRIC_KEYS = (
    "operating_cashflow",
    "operating_cashflow_gross",
    "operating_cashflow_prev",
    "free_cashflow",
    "free_cashflow_prev",
    "capital_expenditure",
    "net_income_adjusted",
    "net_income_adjusted_prev",
    "basic_eps",
    "basic_eps_prev",
    "basic_eps_growth_pct",
    "diluted_eps",
    "diluted_eps_prev",
    "diluted_eps_growth_pct",
    "earnings_growth_pct_source",
    "dividends_paid",
    "fcf_dividend_coverage_gross",
    "fcf_dividend_coverage_net",
    "fcf_definition_divergence",
    "fcf_divergence_flagged",
    "interim_eps_decline_pct",
    "interim_dividend_cut_pct",
    "adjusted_eps_growth_pct",
    "adjusted_eps_growth_screen_pct",
    "filing_latest_adjusted_eps_growth_pct",
    "adjusted_eps_filing_screen_divergence_warning",
    "yahoo_normalized_income_growth_pct",
    "revenue",
    "revenue_prev",
    "revenue_growth_filing_pct",
)

_RESEARCH_ROOTS = (
    Path("docs/data/research"),
    Path("output/research"),
)

FCF_DIVERGENCE_THRESHOLD = 0.50
FCF_FILING_SCREEN_DIVERGENCE_THRESHOLD = 0.25
FCF_UNIVERSE_DIVERGENCE_THRESHOLD = 0.15
FCF_DEFINITION_DIVERGENCE_THRESHOLD = 0.15
PROFIT_TO_CASH_YOY_DECLINE_PP_THRESHOLD = 15.0
FCF_YIELD_COMPANY_TOLERANCE = 0.25
FCF_MAJORITY_AGREE_THRESHOLD = 0.25
FCF_SIGN_DIVERGENCE_MIN_ABS = 50_000_000.0
EARNINGS_GROWTH_BPS_DIVERGENCE_THRESHOLD = 0.03
FCF_YIELD_MODEL_ID = "fcf_yield"
FCF_YIELD_DEPENDENT_MODEL_IDS = (
    FCF_YIELD_MODEL_ID,
    "composite_value",
    "quality_value",
)
HIGH_DIVIDEND_MODEL_ID = "high_dividend"
DIVIDEND_GROWTH_MODEL_ID = "dividend_growth"
DIVIDEND_FCF_BASIS_SUPPRESS_MODEL_IDS = (
    HIGH_DIVIDEND_MODEL_ID,
    DIVIDEND_GROWTH_MODEL_ID,
)
FCF_YIELD_UNIT_ERROR_MAX_IMPLIED_YIELD = 0.002
FCF_YIELD_UNIT_ERROR_MIN_CANONICAL_GBP = 100_000_000.0
HEADLINE_DIVIDEND_YIELD_FCF_MISMATCH_MIN_PP = 0.15
HEADLINE_DIVIDEND_YIELD_FCF_NOTE_MARKER = "headline dividend yield vs filing FCF cover"
# FGP-style: statutory filing OCF−CapEx ~5× company APM FCF while yield uses company KPI.
FCF_COMPANY_FILING_YIELD_SUPPRESS_MIN_RATIO = 4.9
# Prefer company-adjusted, then filing-aligned, never Yahoo TTM when a non-TTM peer agrees.
_FCF_MAJORITY_PREFERENCE = ("company_adjusted", "filing_aligned", "screen_ttm")
_FX_TO_USD = {"USD": 1.0, "GBP": 1.35, "EUR": 1.10}

_COMPANY_ADJUSTED_FCF_RES = (
    re.compile(
        r"(?:group\s+)?(?:adjusted\s+)?free\s+cash\s+flow\s+of\s+([£$€]?)\s*([\d,.]+)\s*m",
        re.IGNORECASE,
    ),
    re.compile(
        r"^Free cash flow\s+([\d,.]+)\s+[\d,.]+",
        re.IGNORECASE | re.MULTILINE,
    ),
    re.compile(
        r"Free Cash Flow\s+[\d.()]+\s+[\d.()]+\s+[\d.()]+\s+[\d.]+\s+([\d,.]+)\b",
        re.IGNORECASE,
    ),
)


def _sorted_financial_years(section: dict[str, Any]) -> list[str]:
    return sorted((str(year) for year in section.keys()), reverse=True)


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


def _filing_aligned_fcf_from_year_rows(year_rows: dict[str, Any]) -> float | None:
    """Reported-year FCF as OCF plus capital expenditure (CapEx is negative in Yahoo)."""
    ocf = _annual_label_value(year_rows, _OPERATING_CASHFLOW_LABELS)
    capex = _annual_label_value(year_rows, _CAPEX_LABELS)
    if ocf is not None and capex is not None:
        return float(ocf) + float(capex)
    return _annual_label_value(year_rows, _FREE_CASHFLOW_LABELS)


def _parse_gross_operating_amount(raw: str) -> float | None:
    try:
        amount = float(raw.replace(",", ""))
    except (TypeError, ValueError):
        return None
    if amount == 0:
        return 0.0
    # Table rows in filing bodies are often in thousands; prose uses millions.
    if amount >= 1_000_000:
        return amount
    if amount >= 1_000:
        return amount * 1_000.0
    return amount * 1_000_000.0


def parse_gross_cash_from_operations(text: str) -> float | None:
    """Parse gross cash generated from operations from filing prose or tables."""
    if not text:
        return None
    for pattern in _GROSS_OPERATING_CASHFLOW_RES:
        match = pattern.search(text)
        if not match:
            continue
        amount = _parse_gross_operating_amount(str(match.group(1)))
        if amount is not None and amount > 0:
            return amount
    return None


def extract_gross_cash_from_operations_for_ticker(
    ticker: str,
    *,
    output_dir: Path | None = None,
) -> float | None:
    """Return annual gross cash-from-operations when annual filing bodies expose it."""
    for body in _iter_filing_bodies(ticker, output_dir=output_dir, periods=("annual",)):
        parsed = parse_gross_cash_from_operations(body)
        if parsed is not None:
            return parsed
    return None


def fcf_dividend_coverage(
    free_cashflow: float | None,
    dividends_paid: float | None,
) -> float | None:
    """Return FCF divided by annual cash dividends when both are available."""
    if free_cashflow is None or (isinstance(free_cashflow, float) and pd.isna(free_cashflow)):
        return None
    if dividends_paid is None or (isinstance(dividends_paid, float) and pd.isna(dividends_paid)):
        return None
    dividends = abs(float(dividends_paid))
    if dividends <= 0:
        return None
    return float(free_cashflow) / dividends


def filing_aligned_fcf(
    operating_cashflow: float | None,
    capital_expenditure: float | None,
    *,
    free_cashflow: float | None = None,
) -> float | None:
    """FCF as net operating cash plus capital expenditure (CapEx is negative in Yahoo)."""
    if operating_cashflow is not None and capital_expenditure is not None:
        return float(operating_cashflow) + float(capital_expenditure)
    return free_cashflow


def compute_dual_fcf_dividend_coverage(
    *,
    operating_cashflow: float | None,
    operating_cashflow_gross: float | None,
    capital_expenditure: float | None,
    dividends_paid: float | None,
    free_cashflow: float | None = None,
) -> dict[str, float | None]:
    """Return gross- and net-OCF FCF/dividend coverage ratios from one fiscal period.

    All inputs must refer to the same annual period (annual OCF, annual capex, annual
    dividends). Never pair interim/H1 operating cash with full-year capex or dividends.
    """
    net_fcf = filing_aligned_fcf(
        operating_cashflow,
        capital_expenditure,
        free_cashflow=free_cashflow,
    )
    gross_fcf = (
        filing_aligned_fcf(operating_cashflow_gross, capital_expenditure)
        if operating_cashflow_gross is not None
        else None
    )
    return {
        "fcf_dividend_coverage_net": fcf_dividend_coverage(net_fcf, dividends_paid),
        "fcf_dividend_coverage_gross": fcf_dividend_coverage(gross_fcf, dividends_paid),
    }


def build_labelled_fcf_dividend_coverage(
    *,
    fcf_dividend_coverage_net: float | None,
    fcf_dividend_coverage_gross: float | None,
) -> dict[str, dict[str, Any]]:
    """Return dual dividend-coverage ratios with explicit statutory vs management labels."""
    return {
        "statutory_ocf_minus_capex": {
            "label": "Statutory OCF−CapEx",
            "ratio": fcf_dividend_coverage_net,
        },
        "management_cash_generated_minus_capex": {
            "label": "Management cash-generated−CapEx",
            "ratio": fcf_dividend_coverage_gross,
        },
    }


def labelled_fcf_dividend_coverage_for_snapshot(
    *,
    fcf_definition_divergence: bool,
    fcf_dividend_coverage_net: float | None,
    fcf_dividend_coverage_gross: float | None,
) -> dict[str, dict[str, Any]] | None:
    """Labelled dual cover for ``screening_snapshot`` only when OCF definitions diverge."""
    if not fcf_definition_divergence:
        return None
    labelled = build_labelled_fcf_dividend_coverage(
        fcf_dividend_coverage_net=fcf_dividend_coverage_net,
        fcf_dividend_coverage_gross=fcf_dividend_coverage_gross,
    )
    if (
        labelled["statutory_ocf_minus_capex"]["ratio"] is None
        and labelled["management_cash_generated_minus_capex"]["ratio"] is None
    ):
        return None
    return labelled


_MANAGEMENT_IR_BRIDGE_TYPES = frozenset(
    {
        "management_free_cash_flow_bridge",
        "management_cash_flow_bridge",
        "management_cash_flow",
    }
)


def _ir_bridge_management_fcf_amount(bridge: dict[str, Any]) -> float | None:
    """Return management-definition FCF (absolute currency) from an IR bridge row."""
    derived = bridge.get("derived") or {}
    if isinstance(derived, dict):
        for key in (
            "operating_minus_replacement_capex_millions",
            "operating_minus_capex_millions",
            "total_fcf_millions",
            "free_cash_flow_current_millions",
        ):
            raw = derived.get(key)
            if raw is None:
                continue
            try:
                return float(raw) * 1_000_000.0
            except (TypeError, ValueError):
                continue

    by_label: dict[str, dict[str, Any]] = {}
    for row in bridge.get("lines") or []:
        if not isinstance(row, dict):
            continue
        label = str(row.get("label") or "").strip()
        if label:
            by_label[label] = row

    ocf_row = by_label.get("cash_generated_from_operations") or by_label.get("operating_cash_flow")
    capex_row = by_label.get("replacement_capital_expenditure") or by_label.get(
        "capex_infrastructure"
    )
    if ocf_row and capex_row:
        try:
            ocf_m = float(ocf_row.get("amount_millions"))
            capex_m = float(capex_row.get("amount_millions"))
        except (TypeError, ValueError):
            return None
        return (ocf_m + capex_m) * 1_000_000.0
    return None


def _select_management_ir_bridge(payload: dict[str, Any]) -> dict[str, Any] | None:
    bridges = [row for row in (payload.get("bridges") or []) if isinstance(row, dict)]
    if not bridges:
        return None

    def _rank(bridge: dict[str, Any]) -> tuple[int, int]:
        bridge_type = str(bridge.get("bridge_type") or "")
        annual = 0 if _annual_period_label(str(bridge.get("period") or "")) else 1
        management = 0 if bridge_type in _MANAGEMENT_IR_BRIDGE_TYPES else 1
        return (management, annual)

    bridges.sort(key=_rank)
    for bridge in bridges:
        if _ir_bridge_management_fcf_amount(bridge) is not None:
            return bridge
    return None


def dual_fcf_dividend_coverage_from_ir_presentation_metrics(
    ticker: str,
    *,
    output_dir: Path | None = None,
    operating_cashflow: float | None = None,
    operating_cashflow_gross: float | None = None,
    capital_expenditure: float | None = None,
    dividends_paid: float | None = None,
    free_cashflow: float | None = None,
) -> dict[str, float | None]:
    """Prefer IR presentation bridges for management FCF/dividend cover when indexed."""
    payload = load_ir_presentation_metrics(ticker, output_dir=output_dir)
    bridge = _select_management_ir_bridge(payload) if payload else None
    management_fcf = _ir_bridge_management_fcf_amount(bridge) if bridge else None

    gross_ocf = operating_cashflow_gross
    if management_fcf is not None and gross_ocf is None:
        gross_cover = fcf_dividend_coverage(management_fcf, dividends_paid)
    else:
        gross_cover = None

    coverage = compute_dual_fcf_dividend_coverage(
        operating_cashflow=operating_cashflow,
        operating_cashflow_gross=gross_ocf,
        capital_expenditure=capital_expenditure,
        dividends_paid=dividends_paid,
        free_cashflow=free_cashflow,
    )
    if gross_cover is not None:
        coverage["fcf_dividend_coverage_gross"] = gross_cover
    return coverage


def format_dual_fcf_dividend_cover_research_prompt(
    *,
    fcf_dividend_coverage_net: float | None,
    fcf_dividend_coverage_gross: float | None,
    ir_presentation_primary: bool = False,
) -> str:
    """Research prompt line requiring explicit statutory vs management dividend cover."""
    prompt = (
        "Report dual FCF/dividend cover explicitly: statutory OCF−CapEx vs management "
        "cash-generated−CapEx (do not conflate the two definitions)."
    )
    if ir_presentation_primary:
        prompt += " Prefer ir_presentation_metrics.json reconciliation bridges as primary evidence."
    parts: list[str] = []
    if fcf_dividend_coverage_net is not None:
        parts.append(f"statutory {fcf_dividend_coverage_net:.2f}×")
    if fcf_dividend_coverage_gross is not None:
        parts.append(f"management {fcf_dividend_coverage_gross:.2f}×")
    if parts:
        prompt += f" Screen baseline: {' vs '.join(parts)}."
    return prompt


def enrich_screening_snapshot_fcf_research_prompts(
    snapshot: dict[str, Any],
    *,
    output_dir: Path | None = None,
) -> dict[str, Any]:
    """Attach research prompts when OCF/FCF definitions diverge on the screening snapshot."""
    updated = dict(snapshot)
    divergence_raw = updated.get("fcf_definition_divergence")
    if divergence_raw is None or (isinstance(divergence_raw, float) and pd.isna(divergence_raw)):
        return updated
    if not bool(divergence_raw):
        return updated

    ticker = str(updated.get("ticker") or "").strip().upper()
    ir_primary = bool(ticker and load_ir_presentation_metrics(ticker, output_dir=output_dir))
    prompt = format_dual_fcf_dividend_cover_research_prompt(
        fcf_dividend_coverage_net=_float_or_none(updated.get("fcf_dividend_coverage_net")),
        fcf_dividend_coverage_gross=_float_or_none(updated.get("fcf_dividend_coverage_gross")),
        ir_presentation_primary=ir_primary,
    )
    existing = [
        str(item).strip() for item in (updated.get("research_prompts") or []) if str(item).strip()
    ]
    if prompt not in existing:
        existing.append(prompt)
    updated["research_prompts"] = existing
    return updated


def _backfill_snapshot_dual_coverage_from_ir(
    snapshot: dict[str, Any],
    *,
    output_dir: Path | None,
) -> dict[str, Any]:
    """Fill missing dual dividend-cover ratios from IR bridges before export."""
    updated = dict(snapshot)
    ticker = str(updated.get("ticker") or "").strip().upper()
    if not ticker:
        return updated

    divergence_raw = updated.get("fcf_definition_divergence")
    if divergence_raw is None or (isinstance(divergence_raw, float) and pd.isna(divergence_raw)):
        divergence = ocf_definition_diverges(
            _float_or_none(updated.get("operating_cashflow")),
            _float_or_none(updated.get("operating_cashflow_gross")),
        )
    else:
        divergence = bool(divergence_raw)
    if not divergence:
        return updated

    net = _float_or_none(updated.get("fcf_dividend_coverage_net"))
    gross = _float_or_none(updated.get("fcf_dividend_coverage_gross"))
    if net is not None and gross is not None:
        return updated

    financials = load_cached_financials(ticker, output_dir=output_dir)
    cash_metrics = extract_cashflow_metrics_from_annual_financials(financials) if financials else {}
    operating_cashflow = _float_or_none(updated.get("operating_cashflow"))
    if operating_cashflow is None:
        operating_cashflow = cash_metrics.get("operating_cashflow")
    operating_cashflow_gross = _float_or_none(updated.get("operating_cashflow_gross"))
    if operating_cashflow_gross is None:
        operating_cashflow_gross = extract_gross_cash_from_operations_for_ticker(
            ticker,
            output_dir=output_dir,
        )
    capital_expenditure = _float_or_none(updated.get("capital_expenditure"))
    if capital_expenditure is None:
        capital_expenditure = cash_metrics.get("capital_expenditure")
    dividends_paid = _float_or_none(updated.get("dividends_paid"))
    if dividends_paid is None and financials:
        dividends_paid = extract_dividends_paid_from_annual_financials(financials)
    free_cashflow = _float_or_none(updated.get("free_cashflow"))
    if free_cashflow is None:
        free_cashflow = cash_metrics.get("free_cashflow")

    coverage = dual_fcf_dividend_coverage_from_ir_presentation_metrics(
        ticker,
        output_dir=output_dir,
        operating_cashflow=operating_cashflow,
        operating_cashflow_gross=operating_cashflow_gross,
        capital_expenditure=capital_expenditure,
        dividends_paid=dividends_paid,
        free_cashflow=free_cashflow,
    )
    if net is None and coverage.get("fcf_dividend_coverage_net") is not None:
        updated["fcf_dividend_coverage_net"] = coverage["fcf_dividend_coverage_net"]
    if gross is None and coverage.get("fcf_dividend_coverage_gross") is not None:
        updated["fcf_dividend_coverage_gross"] = coverage["fcf_dividend_coverage_gross"]
    return updated


def enrich_screening_snapshot_fcf_dividend_coverage(
    snapshot: dict[str, Any],
    *,
    output_dir: Path | None = None,
) -> dict[str, Any]:
    """Backfill labelled dual dividend cover on snapshot dicts that only have scalar ratios."""
    updated = _backfill_snapshot_dual_coverage_from_ir(snapshot, output_dir=output_dir)
    existing = updated.get("fcf_dividend_coverage")
    if isinstance(existing, dict):
        statutory = existing.get("statutory_ocf_minus_capex") or {}
        management = existing.get("management_cash_generated_minus_capex") or {}
        if statutory.get("ratio") is not None or management.get("ratio") is not None:
            return enrich_screening_snapshot_fcf_research_prompts(
                updated,
                output_dir=output_dir,
            )

    net = _float_or_none(updated.get("fcf_dividend_coverage_net"))
    gross = _float_or_none(updated.get("fcf_dividend_coverage_gross"))
    if net is None or gross is None:
        note_flag, note_net, note_gross = parse_fcf_definition_divergence_coverage_from_action_note(
            str(updated.get("action_note") or "")
        )
        if note_flag:
            updated["fcf_definition_divergence"] = True
            if net is None and note_net is not None:
                net = note_net
                updated["fcf_dividend_coverage_net"] = net
            if gross is None and note_gross is not None:
                gross = note_gross
                updated["fcf_dividend_coverage_gross"] = gross

    divergence_raw = updated.get("fcf_definition_divergence")
    if divergence_raw is not None and not (
        isinstance(divergence_raw, float) and pd.isna(divergence_raw)
    ):
        divergence = bool(divergence_raw)
    else:
        divergence = ocf_definition_diverges(
            _float_or_none(updated.get("operating_cashflow")),
            _float_or_none(updated.get("operating_cashflow_gross")),
        )
        if divergence:
            updated["fcf_definition_divergence"] = True

    labelled = labelled_fcf_dividend_coverage_for_snapshot(
        fcf_definition_divergence=divergence,
        fcf_dividend_coverage_net=net,
        fcf_dividend_coverage_gross=gross,
    )
    if labelled is not None:
        updated["fcf_dividend_coverage"] = labelled
    updated = enrich_screening_snapshot_headline_dividend_fcf_reconciliation(
        updated,
        output_dir=output_dir,
    )
    return enrich_screening_snapshot_fcf_research_prompts(updated, output_dir=output_dir)


def screening_headline_dividend_yield_fraction(snapshot: dict[str, Any]) -> float | None:
    """Screen dividend yield as a decimal fraction from persisted snapshot inputs."""
    inputs = snapshot.get("screening_inputs")
    if isinstance(inputs, dict):
        raw = _float_or_none(inputs.get("dividend_yield_raw"))
        if raw is not None:
            return float(raw)
    metrics = snapshot.get("key_metrics")
    if isinstance(metrics, dict):
        label = metrics.get("Yield")
        if label is not None and str(label).strip():
            text = str(label).strip().replace("%", "")
            try:
                parsed = float(text)
            except ValueError:
                return None
            return parsed / 100.0 if parsed > 1.0 else parsed
    return None


def filing_implied_dividend_yield_from_fcf_cover(
    *,
    filing_aligned_fcf: float | None,
    market_cap: float | None,
    fcf_dividend_coverage_net: float | None,
) -> float | None:
    """Dividend yield implied by filing FCF yield and statutory net cover (fcf_yield / cover)."""
    if filing_aligned_fcf is None or market_cap is None or fcf_dividend_coverage_net is None:
        return None
    if market_cap <= 0 or fcf_dividend_coverage_net <= 0:
        return None
    fcf_yield = float(filing_aligned_fcf) / float(market_cap)
    return fcf_yield / float(fcf_dividend_coverage_net)


def filing_cash_dividend_yield(
    dividends_paid: float | None,
    market_cap: float | None,
) -> float | None:
    """Cash dividend yield from absolute dividends paid and market cap."""
    if dividends_paid is None or market_cap is None:
        return None
    if market_cap <= 0:
        return None
    dividends = abs(float(dividends_paid))
    if dividends <= 0:
        return None
    return dividends / float(market_cap)


def headline_dividend_yield_fcf_mismatch_flagged(
    *,
    headline_yield: float | None,
    filing_implied_yield: float | None,
    min_abs_pp: float = HEADLINE_DIVIDEND_YIELD_FCF_MISMATCH_MIN_PP,
) -> bool:
    """True when the screen yield headline diverges from filing FCF/cover-implied yield."""
    if headline_yield is None or filing_implied_yield is None:
        return False
    if headline_yield <= 0 or filing_implied_yield < 0:
        return False
    return abs(float(headline_yield) - float(filing_implied_yield)) >= float(min_abs_pp)


def _latest_annual_dividend_policy_row(payload: dict[str, Any]) -> dict[str, Any] | None:
    policies = [row for row in (payload.get("dividend_policy") or []) if isinstance(row, dict)]
    if not policies:
        return None
    annual = [row for row in policies if _annual_period_label(str(row.get("period") or ""))]
    return (annual or policies)[0]


def _dividend_policy_from_ir_presentation(
    ticker: str,
    *,
    output_dir: Path | None = None,
) -> list[dict[str, Any]]:
    """Dividend policy rows from IR metrics JSON (even when no FCF bridges are indexed)."""
    payload = load_ir_presentation_metrics(ticker, output_dir=output_dir)
    if payload:
        policies = payload.get("dividend_policy") or []
        return [row for row in policies if isinstance(row, dict)]
    for path in _ir_presentation_metrics_candidates(ticker, output_dir=output_dir):
        resolved = resolve_json_path(path)
        if resolved is None:
            continue
        try:
            raw = read_json(resolved)
        except (OSError, ValueError, TypeError):
            continue
        if not isinstance(raw, dict):
            continue
        policies = raw.get("dividend_policy") or []
        return [row for row in policies if isinstance(row, dict)]
    return []


def dividend_ordinary_special_components_from_ir(
    ticker: str,
    *,
    output_dir: Path | None = None,
) -> dict[str, Any]:
    """Ordinary vs special DPS decomposition from indexed IR dividend_policy rows."""
    policies = _dividend_policy_from_ir_presentation(ticker, output_dir=output_dir)
    if not policies:
        return {
            "dividend_ordinary_special_flagged": False,
            "dividend_ordinary_pence": None,
            "dividend_special_pence": None,
        }
    policy = _latest_annual_dividend_policy_row({"dividend_policy": policies})
    if not policy:
        return {
            "dividend_ordinary_special_flagged": False,
            "dividend_ordinary_pence": None,
            "dividend_special_pence": None,
        }
    ordinary = _float_or_none(policy.get("ordinary_dividend_pence"))
    if ordinary is None:
        ordinary = _float_or_none(policy.get("final_dividend_pence"))
    total = _float_or_none(policy.get("total_dividend_pence"))
    if total is None:
        total = _float_or_none(policy.get("full_year_dividend_pence"))
    special = _float_or_none(policy.get("special_dividend_pence"))
    flagged = False
    if special is not None and special > 0:
        flagged = True
    elif ordinary is not None and total is not None and total > ordinary + 0.001:
        special = total - ordinary
        flagged = True
    return {
        "dividend_ordinary_special_flagged": flagged,
        "dividend_ordinary_pence": ordinary,
        "dividend_special_pence": special,
    }


def format_headline_dividend_yield_fcf_reconciliation_note(
    *,
    headline_yield: float,
    filing_implied_yield: float,
    fcf_dividend_coverage_net: float | None,
    dividend_ordinary_pence: float | None = None,
    dividend_special_pence: float | None = None,
) -> str:
    """Compact export note reconciling headline yield with filing-aligned FCF cover."""
    cover_bit = (
        f" (statutory {fcf_dividend_coverage_net:.2f}×)"
        if fcf_dividend_coverage_net is not None
        else ""
    )
    note = (
        f"{HEADLINE_DIVIDEND_YIELD_FCF_NOTE_MARKER}: screen {headline_yield:.1%} vs "
        f"filing-implied {filing_implied_yield:.1%}{cover_bit}"
    )
    if dividend_ordinary_pence is not None and dividend_special_pence is not None:
        if dividend_special_pence > 0:
            note += (
                f"; ordinary {dividend_ordinary_pence:.2f}p + special "
                f"{dividend_special_pence:.2f}p DPS"
            )
    elif dividend_ordinary_pence is not None:
        note += f"; ordinary DPS {dividend_ordinary_pence:.2f}p"
    return note


def recompute_snapshot_filing_aligned_dividend_coverage_net(
    snapshot: dict[str, Any],
    *,
    output_dir: Path | None = None,
) -> dict[str, Any]:
    """Recompute statutory net dividend cover from filing-aligned FCF on export paths."""
    updated = dict(snapshot)
    ticker = str(updated.get("ticker") or "").strip().upper()
    series = pd.Series(updated)
    screen_ttm = screen_ttm_from_row(series)
    fcf_bundle: dict[str, Any] = {}
    if ticker:
        fcf_bundle = reconcile_fcf_for_ticker(
            ticker,
            screen_ttm=screen_ttm,
            output_dir=output_dir,
        )
    nested = updated.get("fcf")
    if isinstance(nested, dict):
        for key, value in nested.items():
            if value is not None:
                fcf_bundle[key] = value
    definition = bool(updated.get("fcf_definition_divergence")) or bool(
        fcf_bundle.get("fcf_definition_divergence")
    )
    if (
        not fcf_filing_screen_mismatch(
            filing_aligned=fcf_bundle.get("filing_aligned"),
            screen_ttm=screen_ttm,
            divergence_flagged=bool(fcf_bundle.get("divergence_flagged")),
        )
        and not definition
    ):
        return updated
    overlay_fcf = overlay_free_cashflow_from_bundle(series, fcf_bundle)
    dividends_paid = _float_or_none(updated.get("dividends_paid"))
    if overlay_fcf is None or dividends_paid is None:
        return updated
    recomputed = fcf_dividend_coverage(overlay_fcf, dividends_paid)
    if recomputed is None or (isinstance(recomputed, float) and pd.isna(recomputed)):
        return updated
    updated["fcf_dividend_coverage_net"] = float(recomputed)
    return updated


def enrich_screening_snapshot_headline_dividend_fcf_reconciliation(
    snapshot: dict[str, Any],
    *,
    output_dir: Path | None = None,
) -> dict[str, Any]:
    """Flag headline yield vs filing FCF cover gaps and ordinary vs special DPS components."""
    updated = recompute_snapshot_filing_aligned_dividend_coverage_net(
        snapshot,
        output_dir=output_dir,
    )
    ticker = str(updated.get("ticker") or "").strip().upper()
    series = pd.Series(updated)
    screen_ttm = screen_ttm_from_row(series)
    fcf_bundle: dict[str, Any] = {}
    if ticker:
        fcf_bundle = reconcile_fcf_for_ticker(
            ticker,
            screen_ttm=screen_ttm,
            output_dir=output_dir,
        )
    nested = updated.get("fcf")
    if isinstance(nested, dict):
        for key, value in nested.items():
            if value is not None:
                fcf_bundle[key] = value

    components = (
        dividend_ordinary_special_components_from_ir(ticker, output_dir=output_dir)
        if ticker
        else {
            "dividend_ordinary_special_flagged": False,
            "dividend_ordinary_pence": None,
            "dividend_special_pence": None,
        }
    )
    if components["dividend_ordinary_special_flagged"]:
        updated["dividend_ordinary_special_flagged"] = True
        if components["dividend_ordinary_pence"] is not None:
            updated["dividend_ordinary_pence"] = components["dividend_ordinary_pence"]
        if components["dividend_special_pence"] is not None:
            updated["dividend_special_pence"] = components["dividend_special_pence"]

    headline_yield = screening_headline_dividend_yield_fraction(updated)
    market_cap = _float_or_none(updated.get("market_cap"))
    cover_net = _float_or_none(updated.get("fcf_dividend_coverage_net"))
    overlay_fcf = overlay_free_cashflow_from_bundle(series, fcf_bundle)
    implied_yield = filing_implied_dividend_yield_from_fcf_cover(
        filing_aligned_fcf=overlay_fcf,
        market_cap=market_cap,
        fcf_dividend_coverage_net=cover_net,
    )
    if implied_yield is None:
        implied_yield = filing_cash_dividend_yield(
            _float_or_none(updated.get("dividends_paid")),
            market_cap,
        )

    mismatch = headline_dividend_yield_fcf_mismatch_flagged(
        headline_yield=headline_yield,
        filing_implied_yield=implied_yield,
    )
    updated["headline_dividend_yield_fcf_mismatch_flagged"] = mismatch
    if not mismatch or headline_yield is None or implied_yield is None:
        return updated

    note = format_headline_dividend_yield_fcf_reconciliation_note(
        headline_yield=headline_yield,
        filing_implied_yield=implied_yield,
        fcf_dividend_coverage_net=cover_net,
        dividend_ordinary_pence=components.get("dividend_ordinary_pence"),
        dividend_special_pence=components.get("dividend_special_pence"),
    )
    action_note = str(updated.get("action_note") or "")
    if note.lower() not in action_note.lower():
        updated["action_note"] = f"{action_note} | {note}" if action_note else note
    return updated


def ocf_definition_diverges(
    operating_cashflow: float | None,
    operating_cashflow_gross: float | None,
    *,
    threshold: float = FCF_DEFINITION_DIVERGENCE_THRESHOLD,
) -> bool:
    """True when management gross OCF exceeds statutory net OCF by more than ``threshold``."""
    if operating_cashflow is None or operating_cashflow_gross is None:
        return False
    if isinstance(operating_cashflow, float) and pd.isna(operating_cashflow):
        return False
    if isinstance(operating_cashflow_gross, float) and pd.isna(operating_cashflow_gross):
        return False
    statutory = float(operating_cashflow)
    gross = float(operating_cashflow_gross)
    if gross <= statutory:
        return False
    if statutory == 0:
        return gross > 0
    return (gross - statutory) / abs(statutory) > threshold


_PROFIT_TO_CASH_RATIO_PAIR_RES = (
    re.compile(
        r"profit[- ]to[- ]cash(?:\s+conversion)?(?:\s+ratio)?\s+"
        r"(\d+(?:\.\d+)?)\s*%\s+(\d+(?:\.\d+)?)\s*%",
        re.IGNORECASE,
    ),
    re.compile(
        r"profit[- ]to[- ]cash(?:\s+conversion)?\s+"
        r"(\d+(?:\.\d+)?)\s*%\s*\(\s*\d{4}\s*:\s*(\d+(?:\.\d+)?)\s*%\s*\)",
        re.IGNORECASE,
    ),
    re.compile(
        r"profit[- ]to[- ]cash(?:\s+conversion)?\s+was\s+(\d+(?:\.\d+)?)\s*%\s*"
        r"\(\s*\d{4}\s*:\s*(\d+(?:\.\d+)?)\s*%\s*\)",
        re.IGNORECASE,
    ),
)


def parse_profit_to_cash_ratio_pair(text: str) -> tuple[float, float] | None:
    """Return (current %, prior %) from FY-style profit-to-cash disclosure lines."""
    if not text or not text.strip():
        return None
    for pattern in _PROFIT_TO_CASH_RATIO_PAIR_RES:
        match = pattern.search(text)
        if match is None:
            continue
        try:
            current = float(match.group(1))
            prior = float(match.group(2))
        except (TypeError, ValueError):
            continue
        if not (0 < current <= 200 and 0 < prior <= 200):
            continue
        return current, prior
    return None


def profit_to_cash_yoy_decline_pp(current_pct: float, prior_pct: float) -> float:
    """Year-on-year decline in profit-to-cash conversion (percentage points)."""
    return float(prior_pct) - float(current_pct)


def extract_profit_to_cash_yoy_decline_pp_from_bodies(
    bodies: list[str],
    *,
    min_decline_pp: float = PROFIT_TO_CASH_YOY_DECLINE_PP_THRESHOLD,
) -> float | None:
    """Latest-year YoY profit-to-cash decline (pp) found across cached filing bodies."""
    _, _, decline = _select_profit_to_cash_yoy_decline(bodies, min_decline_pp=min_decline_pp)
    return decline


def _select_profit_to_cash_yoy_decline(
    bodies: list[str],
    *,
    min_decline_pp: float = PROFIT_TO_CASH_YOY_DECLINE_PP_THRESHOLD,
) -> tuple[float | None, float | None, float | None]:
    """Pick the most recent FY ratio (lowest current %) with material YoY decline."""
    best_pair: tuple[float, float] | None = None
    best_decline: float | None = None
    for body in bodies:
        pair = parse_profit_to_cash_ratio_pair(body)
        if pair is None:
            continue
        decline = profit_to_cash_yoy_decline_pp(pair[0], pair[1])
        if decline < min_decline_pp:
            continue
        if best_pair is None or pair[0] < best_pair[0]:
            best_pair = pair
            best_decline = decline
    if best_pair is None or best_decline is None:
        return None, None, None
    return best_pair[0], best_pair[1], best_decline


def profit_to_cash_yoy_decline_for_ticker(
    ticker: str,
    *,
    output_dir: Path | None = None,
    min_decline_pp: float = PROFIT_TO_CASH_YOY_DECLINE_PP_THRESHOLD,
) -> tuple[float | None, float | None, float | None]:
    """Return (current %, prior %, decline pp) when filing prose exceeds ``min_decline_pp``."""
    bodies = load_filing_bodies_for_ticker(ticker, output_dir=output_dir)
    return _select_profit_to_cash_yoy_decline(bodies, min_decline_pp=min_decline_pp)


ADVERTISING_REVENUE_SHARE_MEDIA_THRESHOLD = 0.40
MEDIA_THIN_STATUTORY_FCF_DIVIDEND_COVERAGE_MAX = 1.1
THIN_STATUTORY_FCF_DIVIDEND_COVERAGE_MAX = 1.0
ECONOMIC_MOAT_MODEL_ID = "economic_moat"

_AD_REVENUE_TABLE_RES = (
    re.compile(
        r"Total advertising revenue(?:\s*\(\s*TAR\s*\))?\s+([\d,]+)",
        re.IGNORECASE,
    ),
    re.compile(
        r"Total Advertising Revenue\s*\(\s*TAR\s\)\s+([\d,]+)",
        re.IGNORECASE,
    ),
)
_TOTAL_EXTERNAL_REVENUE_RES = re.compile(
    r"Total external revenue\s+([\d,]+)",
    re.IGNORECASE,
)
_TOTAL_GROUP_REVENUE_RES = re.compile(
    r"^Total revenue\s+([\d,]+)",
    re.IGNORECASE | re.MULTILINE,
)


def _parse_filing_table_millions(raw: str) -> float | None:
    cleaned = str(raw or "").replace(",", "").strip()
    if not cleaned:
        return None
    try:
        value = float(cleaned)
    except (TypeError, ValueError):
        return None
    if value <= 0 or value > 500_000:
        return None
    return value


def parse_advertising_revenue_share(body_text: str) -> float | None:
    """Return advertising revenue as a fraction of group revenue from IR/RNS table rows."""
    if not body_text:
        return None
    ad_amount: float | None = None
    for pattern in _AD_REVENUE_TABLE_RES:
        match = pattern.search(body_text)
        if match is None:
            continue
        ad_amount = _parse_filing_table_millions(match.group(1))
        if ad_amount is not None:
            break
    if ad_amount is None:
        return None

    total_amount: float | None = None
    external = _TOTAL_EXTERNAL_REVENUE_RES.search(body_text)
    if external is not None:
        total_amount = _parse_filing_table_millions(external.group(1))
    if total_amount is None:
        group = _TOTAL_GROUP_REVENUE_RES.search(body_text)
        if group is not None:
            total_amount = _parse_filing_table_millions(group.group(1))
    if total_amount is None or total_amount <= 0 or ad_amount > total_amount:
        return None
    return ad_amount / total_amount


def advertising_revenue_share_for_ticker(
    ticker: str,
    *,
    output_dir: Path | None = None,
) -> float | None:
    """Highest advertising/group revenue share found across cached filing bodies."""
    bodies = load_filing_bodies_for_ticker(ticker, output_dir=output_dir)
    best: float | None = None
    for body in bodies:
        share = parse_advertising_revenue_share(body)
        if share is None:
            continue
        if best is None or share > best:
            best = share
    return best


def resolve_statutory_fcf_dividend_coverage(
    *,
    fcf_dividend_coverage_net: float | None,
    operating_cashflow: float | None = None,
    capital_expenditure: float | None = None,
    dividends_paid: float | None = None,
    free_cashflow: float | None = None,
) -> float | None:
    """Statutory OCF−CapEx dividend cover for media cyclicality overlay decisions."""
    if fcf_dividend_coverage_net is not None and not (
        isinstance(fcf_dividend_coverage_net, float) and pd.isna(fcf_dividend_coverage_net)
    ):
        return float(fcf_dividend_coverage_net)
    statutory_fcf = filing_aligned_fcf(
        operating_cashflow,
        capital_expenditure,
        free_cashflow=free_cashflow,
    )
    return fcf_dividend_coverage(statutory_fcf, dividends_paid)


def _parse_model_failed_criteria(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(item) for item in value]
    if isinstance(value, str) and value.strip():
        try:
            parsed = ast.literal_eval(value)
            if isinstance(parsed, list):
                return [str(item) for item in parsed]
        except (SyntaxError, ValueError):
            return [value]
    return []


def _failed_criteria_include_leverage(failed: list[str]) -> bool:
    return any("leverage" in item.lower() for item in failed)


def economic_moat_fails_on_leverage_from_model_failures(
    model_failures: dict[str, list[str]] | None,
) -> bool:
    """True when persisted report failures show Economic Moat failed on leverage."""
    if not model_failures:
        return False
    reasons = model_failures.get("Economic Moat")
    if not reasons:
        return False
    return _failed_criteria_include_leverage([str(item) for item in reasons])


def economic_moat_fails_on_leverage(ticker_models: pd.DataFrame) -> bool:
    """True when Economic Moat fails specifically on excessive leverage (HIK.L-style)."""
    if ticker_models.empty or "model_id" not in ticker_models.columns:
        return False
    moat = ticker_models[ticker_models["model_id"] == ECONOMIC_MOAT_MODEL_ID]
    if moat.empty:
        return False
    row = moat.iloc[0]
    if bool(row.get("passed")):
        return False
    failed = _parse_model_failed_criteria(row.get("failed_criteria"))
    return _failed_criteria_include_leverage(failed)


def statutory_fcf_dividend_cover_below_one(
    *,
    fcf_dividend_coverage_net: float | None,
    operating_cashflow: float | None = None,
    capital_expenditure: float | None = None,
    dividends_paid: float | None = None,
    free_cashflow: float | None = None,
) -> bool:
    """True when statutory OCF−CapEx dividend cover is strictly below 1.0×."""
    cover = resolve_statutory_fcf_dividend_coverage(
        fcf_dividend_coverage_net=fcf_dividend_coverage_net,
        operating_cashflow=operating_cashflow,
        capital_expenditure=capital_expenditure,
        dividends_paid=dividends_paid,
        free_cashflow=free_cashflow,
    )
    if cover is None or (isinstance(cover, float) and pd.isna(cover)):
        return False
    return float(cover) < THIN_STATUTORY_FCF_DIVIDEND_COVERAGE_MAX


def neutral_watchlist_dividend_caution_triggered(
    *,
    research_verdict: str | None,
    interim_dividend_cut_flagged: bool,
    fcf_dividend_coverage_net: float | None,
) -> bool:
    """Email watchlist (neutral research) with interim cut and thin statutory cover."""
    if not interim_dividend_cut_flagged:
        return False
    if fcf_dividend_coverage_net is None or (
        isinstance(fcf_dividend_coverage_net, float) and pd.isna(fcf_dividend_coverage_net)
    ):
        return False
    if float(fcf_dividend_coverage_net) >= THIN_STATUTORY_FCF_DIVIDEND_COVERAGE_MAX:
        return False
    from value_investor.research.verdict import coerce_research_verdict

    return coerce_research_verdict(research_verdict) == "neutral"


def statutory_fcf_moat_leverage_overlay_triggered(
    *,
    ticker_models: pd.DataFrame,
    fcf_dividend_coverage_net: float | None,
    operating_cashflow: float | None = None,
    capital_expenditure: float | None = None,
    dividends_paid: float | None = None,
    free_cashflow: float | None = None,
    model_failures: dict[str, list[str]] | None = None,
) -> bool:
    """Thin statutory dividend cover with Economic Moat failing on leverage."""
    moat_leverage_fail = economic_moat_fails_on_leverage(ticker_models)
    if not moat_leverage_fail:
        moat_leverage_fail = economic_moat_fails_on_leverage_from_model_failures(model_failures)
    if not moat_leverage_fail:
        return False
    return statutory_fcf_dividend_cover_below_one(
        fcf_dividend_coverage_net=fcf_dividend_coverage_net,
        operating_cashflow=operating_cashflow,
        capital_expenditure=capital_expenditure,
        dividends_paid=dividends_paid,
        free_cashflow=free_cashflow,
    )


_VERDICTS_AT_OR_BELOW_ACCUMULATE = frozenset({"accumulate", "neutral", "caution", "pass"})
_SLUGS_ABOVE_ACCUMULATE = frozenset({"strong_buy", "strongbuy"})


def cap_research_verdict_at_accumulate(verdict: str | None) -> str | None:
    """Ceiling research verdict slugs at accumulate.

    Vocabulary, highest first: accumulate > neutral > caution > pass. Those pass
    through unchanged; anything above accumulate (buy, confirm, strong_buy) becomes
    accumulate. A ceiling never raises a verdict.
    """
    if verdict is None:
        return None
    from value_investor.research.verdict import coerce_research_verdict

    coerced = coerce_research_verdict(verdict)
    if coerced is None:
        raw = str(verdict).strip()
        if re.sub(r"[\s\-]+", "_", raw.lower()) in _SLUGS_ABOVE_ACCUMULATE:
            return "accumulate"
        return raw or None
    if coerced in _VERDICTS_AT_OR_BELOW_ACCUMULATE:
        return coerced
    return "accumulate"


def fcf_three_way_mismatch_flagged(
    *,
    filing_aligned: float | None,
    screen_ttm: float | None,
    company_adjusted: float | None,
    filing_currency: str = "USD",
    company_adjusted_currency: str | None = None,
    threshold: float = FCF_UNIVERSE_DIVERGENCE_THRESHOLD,
) -> bool:
    """True when all three FCF bases are present and at least one pair exceeds ``threshold``."""
    if filing_aligned is None or screen_ttm is None or company_adjusted is None:
        return False
    return fcf_universe_divergence_flagged(
        filing_aligned=filing_aligned,
        screen_ttm=screen_ttm,
        company_adjusted=company_adjusted,
        filing_currency=filing_currency,
        company_adjusted_currency=company_adjusted_currency,
        threshold=threshold,
    )


def fcf_universe_divergence_flagged(
    *,
    filing_aligned: float | None,
    screen_ttm: float | None,
    company_adjusted: float | None,
    filing_currency: str = "USD",
    company_adjusted_currency: str | None = None,
    threshold: float = FCF_UNIVERSE_DIVERGENCE_THRESHOLD,
) -> bool:
    """Universe-level flag when any FCF basis pair exceeds ``threshold`` (default 15%)."""
    pairs: list[tuple[float | None, str | None, float | None, str | None]] = [
        (filing_aligned, filing_currency, screen_ttm, filing_currency),
        (filing_aligned, filing_currency, company_adjusted, company_adjusted_currency),
        (screen_ttm, filing_currency, company_adjusted, company_adjusted_currency),
    ]
    return any(
        fcf_basis_values_diverge(
            a,
            b,
            left_currency=curr_a,
            right_currency=curr_b,
            threshold=threshold,
        )
        for a, curr_a, b, curr_b in pairs
    )


def extract_cashflow_metrics_from_annual_financials(
    financials: dict[str, Any],
) -> dict[str, float | None]:
    """Extract latest (and prior-year) filing-aligned cash-flow metrics."""
    cash_flow = financials.get("cash_flow") or {}
    if not cash_flow:
        return {}

    years = _sorted_financial_years(cash_flow)
    metrics: dict[str, float | None] = {}
    if years:
        latest_rows = cash_flow.get(years[0]) or {}
        metrics["operating_cashflow"] = _annual_label_value(latest_rows, _OPERATING_CASHFLOW_LABELS)
        metrics["capital_expenditure"] = _annual_label_value(latest_rows, _CAPEX_LABELS)
        metrics["free_cashflow"] = _filing_aligned_fcf_from_year_rows(latest_rows)
    if len(years) > 1:
        prior_rows = cash_flow.get(years[1]) or {}
        metrics["operating_cashflow_prev"] = _annual_label_value(
            prior_rows, _OPERATING_CASHFLOW_LABELS
        )
        metrics["free_cashflow_prev"] = _filing_aligned_fcf_from_year_rows(prior_rows)
    return metrics


def extract_income_metrics_from_annual_financials(
    financials: dict[str, Any],
) -> dict[str, float | None]:
    """Extract latest (and prior-year) adjusted earnings from ``financials_annual.json``."""
    income_statement = financials.get("income_statement") or {}
    if not income_statement:
        return {}

    years = _sorted_financial_years(income_statement)
    metrics: dict[str, float | None] = {}
    if years:
        latest_rows = income_statement.get(years[0]) or {}
        metrics["net_income_adjusted"] = _annual_label_value(latest_rows, _ADJUSTED_EARNINGS_LABELS)
        metrics["basic_eps"] = _annual_label_value(latest_rows, _BASIC_EPS_LABELS)
        metrics["diluted_eps"] = _annual_label_value(latest_rows, _DILUTED_EPS_LABELS)
        metrics["revenue"] = _annual_label_value(latest_rows, _REVENUE_LABELS)
    if len(years) > 1:
        prior_rows = income_statement.get(years[1]) or {}
        metrics["net_income_adjusted_prev"] = _annual_label_value(
            prior_rows, _ADJUSTED_EARNINGS_LABELS
        )
        metrics["basic_eps_prev"] = _annual_label_value(prior_rows, _BASIC_EPS_LABELS)
        metrics["diluted_eps_prev"] = _annual_label_value(prior_rows, _DILUTED_EPS_LABELS)
        metrics["revenue_prev"] = _annual_label_value(prior_rows, _REVENUE_LABELS)
    metrics["basic_eps_growth_pct"] = compute_yoy_growth_rate(
        metrics.get("basic_eps"),
        metrics.get("basic_eps_prev"),
    )
    metrics["diluted_eps_growth_pct"] = compute_yoy_growth_rate(
        metrics.get("diluted_eps"),
        metrics.get("diluted_eps_prev"),
    )
    metrics["revenue_growth_filing_pct"] = compute_yoy_growth_rate(
        metrics.get("revenue"),
        metrics.get("revenue_prev"),
    )
    return metrics


def extract_dividends_paid_from_annual_financials(
    financials: dict[str, Any],
) -> float | None:
    """Latest annual cash dividends paid (absolute value) from ``financials_annual.json``."""
    cash_flow = financials.get("cash_flow") or {}
    if not cash_flow:
        return None
    years = _sorted_financial_years(cash_flow)
    if not years:
        return None
    paid = _annual_label_value(cash_flow.get(years[0]) or {}, _DIVIDENDS_PAID_LABELS)
    if paid is None:
        return None
    return abs(float(paid))


def parse_interim_dividend_cut_pct(text: str) -> float | None:
    """Return positive cut fraction (e.g. 0.065 for 6.5%) from interim filing prose."""
    if not text:
        return None
    for pattern in _INTERIM_DIVIDEND_CUT_RES:
        match = pattern.search(text)
        if not match:
            continue
        try:
            pct = float(match.group(1)) / 100.0
        except (TypeError, ValueError):
            continue
        if pct > 0:
            return pct
    return None


def parse_interim_eps_decline_pct(text: str) -> float | None:
    """Return positive decline fraction (e.g. 0.039 for 3.9%) from interim filing prose."""
    if not text:
        return None
    for pattern in _INTERIM_EPS_DECLINE_RES:
        match = pattern.search(text)
        if not match:
            continue
        try:
            pct = float(match.group(1)) / 100.0
        except (TypeError, ValueError):
            continue
        if pct > 0:
            return pct
    return None


def parse_adjusted_eps_growth_pct(text: str) -> float | None:
    """Return signed growth fraction (e.g. 0.16 for +16%) from filing adjusted-EPS prose."""
    if not text:
        return None
    for pattern in _ADJUSTED_EPS_GROWTH_RES:
        match = pattern.search(text)
        if not match:
            continue
        try:
            pct = float(match.group(1)) / 100.0
        except (TypeError, ValueError):
            continue
        if pct != 0:
            return pct
    for pattern in _ADJUSTED_EPS_DECLINE_RES:
        match = pattern.search(text)
        if not match:
            continue
        try:
            pct = float(match.group(1)) / 100.0
        except (TypeError, ValueError):
            continue
        if pct != 0:
            return -pct
    return None


def compute_yoy_growth_rate(current: float | None, previous: float | None) -> float | None:
    """Year-on-year growth rate when both values are available and prior is non-zero."""
    if current is None or previous is None:
        return None
    if isinstance(current, float) and pd.isna(current):
        return None
    if isinstance(previous, float) and pd.isna(previous):
        return None
    prev = float(previous)
    if prev == 0:
        return None
    return (float(current) - prev) / abs(prev)


def earnings_growth_signs_diverge(
    statutory_growth: float | None,
    adjusted_growth: float | None,
) -> bool:
    """True when Yahoo statutory and filing-adjusted growth rates differ in sign."""
    if statutory_growth is None or adjusted_growth is None:
        return False
    if isinstance(statutory_growth, float) and pd.isna(statutory_growth):
        return False
    if isinstance(adjusted_growth, float) and pd.isna(adjusted_growth):
        return False
    statutory = float(statutory_growth)
    adjusted = float(adjusted_growth)
    if statutory == 0 or adjusted == 0:
        return False
    return (statutory > 0) != (adjusted > 0)


def resolve_screen_adjusted_eps_growth_baseline(row: pd.Series) -> float | None:
    """Screen-side adjusted EPS growth before latest filing reconciliation."""
    adjusted = _float_or_none(row.get("adjusted_eps_growth_pct"))
    if adjusted is not None:
        return adjusted
    screen = _float_or_none(row.get("earnings_growth_screen_ttm"))
    if screen is not None:
        return screen
    return _float_or_none(row.get("earnings_growth"))


def adjusted_eps_filing_screen_divergence(
    screen_growth: float | None,
    filing_growth: float | None,
) -> bool:
    """True when latest CH/RNS adjusted EPS YoY disagrees materially with the screen baseline."""
    if screen_growth is None or filing_growth is None:
        return False
    return earnings_growth_bps_diverge(
        screen_growth, filing_growth
    ) or earnings_growth_signs_diverge(
        screen_growth,
        filing_growth,
    )


def earnings_growth_bps_diverge(
    statutory_growth: float | None,
    core_growth: float | None,
    *,
    threshold: float = EARNINGS_GROWTH_BPS_DIVERGENCE_THRESHOLD,
) -> bool:
    """True when statutory and core/adjusted filing growth differ by more than threshold."""
    if statutory_growth is None or core_growth is None:
        return False
    if isinstance(statutory_growth, float) and pd.isna(statutory_growth):
        return False
    if isinstance(core_growth, float) and pd.isna(core_growth):
        return False
    return abs(float(statutory_growth) - float(core_growth)) > threshold


def compute_lynch_peg(
    trailing_pe: float | None,
    earnings_growth: float | None,
) -> float | None:
    """Peter Lynch PEG ratio from P/E and decimal earnings growth."""
    if trailing_pe is None or earnings_growth is None:
        return None
    if isinstance(trailing_pe, float) and pd.isna(trailing_pe):
        return None
    if isinstance(earnings_growth, float) and pd.isna(earnings_growth):
        return None
    pe = float(trailing_pe)
    growth = float(earnings_growth)
    if pe <= 0 or growth <= 0:
        return None
    return pe / (growth * 100)


def _filings_index_candidates(ticker: str, output_dir: Path | None = None) -> list[Path]:
    ticker = ticker.strip().upper()
    candidates: list[Path] = []
    if output_dir is not None:
        candidates.append(
            Path(output_dir) / "research" / ticker / "sources" / "filings" / "filings_index.json"
        )
    for root in _RESEARCH_ROOTS:
        candidates.append(root / ticker / "sources" / "filings" / "filings_index.json")
    return candidates


def _resolve_filing_body_path(body_path: str | None) -> Path | None:
    if not body_path:
        return None
    path = Path(body_path)
    if path.is_file():
        return path
    resolved = resolve_json_path(path)
    if resolved is not None and resolved.is_file():
        return resolved
    return None


def load_latest_interim_filing_body(
    ticker: str,
    *,
    output_dir: Path | None = None,
) -> str | None:
    """Load text from the newest indexed interim filing body when available."""
    for index_path in _filings_index_candidates(ticker, output_dir):
        resolved = resolve_json_path(index_path)
        if resolved is None:
            continue
        try:
            payload = read_json(resolved)
        except (OSError, ValueError, TypeError):
            continue
        if not isinstance(payload, dict):
            continue

        interim_rows = [
            row
            for row in payload.get("filings") or []
            if isinstance(row, dict) and row.get("period") == "interim" and row.get("has_body")
        ]
        if not interim_rows:
            continue

        interim_rows.sort(
            key=lambda row: str(row.get("published_at") or ""),
            reverse=True,
        )
        for row in interim_rows:
            body_path = _resolve_filing_body_path(row.get("body_path"))
            if body_path is None:
                continue
            try:
                return body_path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
    return None


def extract_interim_eps_decline_for_ticker(
    ticker: str,
    *,
    output_dir: Path | None = None,
) -> float | None:
    """Parse interim diluted-EPS decline from cached filing bodies."""
    body = load_latest_interim_filing_body(ticker, output_dir=output_dir)
    if not body:
        return None
    return parse_interim_eps_decline_pct(body)


def extract_interim_dividend_cut_for_ticker(
    ticker: str,
    *,
    output_dir: Path | None = None,
) -> float | None:
    """Parse interim dividend cut from cached filing bodies."""
    body = load_latest_interim_filing_body(ticker, output_dir=output_dir)
    if not body:
        return None
    return parse_interim_dividend_cut_pct(body)


def _iter_filing_bodies(
    ticker: str,
    *,
    output_dir: Path | None = None,
    periods: tuple[str, ...] = ("annual", "interim"),
) -> list[str]:
    """Load filing body text for ``periods`` in reverse published_at order."""
    bodies: list[str] = []
    for index_path in _filings_index_candidates(ticker, output_dir):
        resolved = resolve_json_path(index_path)
        if resolved is None:
            continue
        try:
            payload = read_json(resolved)
        except (OSError, ValueError, TypeError):
            continue
        if not isinstance(payload, dict):
            continue

        rows = [
            row
            for row in payload.get("filings") or []
            if isinstance(row, dict) and row.get("period") in periods and row.get("has_body")
        ]
        if not rows:
            continue

        rows.sort(
            key=lambda row: str(row.get("published_at") or ""),
            reverse=True,
        )
        for row in rows:
            body_path = _resolve_filing_body_path(row.get("body_path"))
            if body_path is None:
                continue
            try:
                bodies.append(body_path.read_text(encoding="utf-8", errors="replace"))
            except OSError:
                continue
        if bodies:
            break
    return bodies


def extract_adjusted_eps_growth_for_ticker(
    ticker: str,
    *,
    output_dir: Path | None = None,
    financials: dict[str, Any] | None = None,
) -> float | None:
    """Parse adjusted-EPS growth from filing bodies only (not Yahoo Normalized Income)."""
    _ = financials
    for body in _iter_filing_bodies(ticker, output_dir=output_dir):
        parsed = parse_adjusted_eps_growth_pct(body)
        if parsed is not None:
            return parsed
    return None


def extract_yahoo_normalized_income_growth_for_ticker(
    ticker: str,
    *,
    output_dir: Path | None = None,
    financials: dict[str, Any] | None = None,
) -> float | None:
    """YoY growth of Yahoo ``Normalized Income`` when filing bodies lack adjusted EPS."""
    payload = (
        financials
        if financials is not None
        else load_cached_financials(ticker, output_dir=output_dir)
    )
    if not payload:
        return None
    income_metrics = extract_income_metrics_from_annual_financials(payload)
    return compute_yoy_growth_rate(
        income_metrics.get("net_income_adjusted"),
        income_metrics.get("net_income_adjusted_prev"),
    )


def extract_filing_metrics_from_annual_financials(
    financials: dict[str, Any],
) -> dict[str, float | None]:
    """Combined cash-flow and adjusted-earnings metrics from cached Yahoo annuals."""
    metrics = extract_cashflow_metrics_from_annual_financials(financials)
    metrics.update(extract_income_metrics_from_annual_financials(financials))
    metrics["dividends_paid"] = extract_dividends_paid_from_annual_financials(financials)
    metrics.update(
        compute_dual_fcf_dividend_coverage(
            operating_cashflow=metrics.get("operating_cashflow"),
            operating_cashflow_gross=metrics.get("operating_cashflow_gross"),
            capital_expenditure=metrics.get("capital_expenditure"),
            dividends_paid=metrics.get("dividends_paid"),
            free_cashflow=metrics.get("free_cashflow"),
        )
    )
    return metrics


def _ir_presentation_metrics_candidates(ticker: str, output_dir: Path | None = None) -> list[Path]:
    ticker = ticker.strip().upper()
    candidates: list[Path] = []
    if output_dir is not None:
        candidates.append(
            Path(output_dir) / "research" / ticker / "sources" / "ir_presentation_metrics.json"
        )
    for root in _RESEARCH_ROOTS:
        candidates.append(root / ticker / "sources" / "ir_presentation_metrics.json")
    return candidates


def load_ir_presentation_metrics(
    ticker: str,
    *,
    output_dir: Path | None = None,
) -> dict[str, Any] | None:
    """Load cached IR presentation bridge metrics when indexed."""
    for path in _ir_presentation_metrics_candidates(ticker, output_dir):
        resolved = resolve_json_path(path)
        if resolved is None:
            continue
        try:
            payload = read_json(resolved)
        except (OSError, ValueError, TypeError):
            continue
        if isinstance(payload, dict) and payload.get("bridges"):
            return payload
    return None


def extract_company_adjusted_fcf_from_reconciliation_bridges(
    ticker: str,
    *,
    output_dir: Path | None = None,
    prefer_annual: bool = True,
) -> tuple[float | None, str | None]:
    """Return company-adjusted FCF totals from IR/RNS reconciliation bridge tables."""
    payload = load_ir_presentation_metrics(ticker, output_dir=output_dir)
    if not payload:
        return None, None

    default_currency = _ticker_reporting_currency(ticker)
    annual: tuple[float | None, str | None] = (None, None)
    interim: tuple[float | None, str | None] = (None, None)

    for bridge in payload.get("bridges") or []:
        if not isinstance(bridge, dict):
            continue
        if bridge.get("bridge_type") != "fcf_by_division":
            continue
        derived = bridge.get("derived") or {}
        total = derived.get("total_fcf_millions")
        if total is None:
            continue
        try:
            amount = float(total) * 1_000_000.0
        except (TypeError, ValueError):
            continue
        currency = str(bridge.get("currency") or default_currency)
        period = str(bridge.get("period") or "").lower()
        if _annual_period_label(period):
            annual = (amount, currency)
        elif interim == (None, None):
            # Keep first non-annual as interim fallback; FY decks mislabelled
            # "interim" are still usable when no true annual bridge exists.
            interim = (amount, currency)

    if prefer_annual and annual != (None, None):
        return annual
    if annual != (None, None):
        return annual
    return interim


def _financials_candidates(ticker: str, output_dir: Path | None = None) -> list[Path]:
    ticker = ticker.strip().upper()
    candidates: list[Path] = []
    if output_dir is not None:
        candidates.append(
            Path(output_dir) / "research" / ticker / "sources" / "financials_annual.json"
        )
    for root in _RESEARCH_ROOTS:
        candidates.append(root / ticker / "sources" / "financials_annual.json")
    return candidates


def yahoo_quarterly_cashflow_usable(financials: dict[str, Any] | None) -> bool:
    """True when cached Yahoo financials include a usable quarterly cash-flow series."""
    if not financials:
        return True
    quarterly = financials.get("quarterly_cashflow")
    if quarterly is None:
        return True
    from value_investor.research.ingest import quarterly_cashflow_has_usable_series

    return quarterly_cashflow_has_usable_series(quarterly)


def resolve_screen_ttm_bases(
    *,
    screen_ttm: float | None,
    financials: dict[str, Any] | None,
    filing_aligned: float | None = None,
    company_adjusted: float | None = None,
) -> dict[str, Any]:
    """Preserve raw Yahoo TTM while dropping it from policy when quarterlies are empty."""
    raw = _float_or_none(screen_ttm)
    unverified = bool(
        raw is not None
        and financials is not None
        and not yahoo_quarterly_cashflow_usable(financials)
    )
    policy_screen = raw
    if unverified and (filing_aligned is not None or company_adjusted is not None):
        policy_screen = None
    return {
        "screen_ttm": raw,
        "screen_ttm_unverified": unverified,
        "screen_ttm_for_policy": policy_screen,
    }


def load_cached_financials(ticker: str, *, output_dir: Path | None = None) -> dict[str, Any] | None:
    """Load ``financials_annual.json`` from committed research stores when present."""
    for path in _financials_candidates(ticker, output_dir):
        resolved = resolve_json_path(path)
        if resolved is None:
            continue
        try:
            payload = read_json(resolved)
        except (OSError, ValueError, TypeError):
            continue
        if isinstance(payload, dict) and (
            payload.get("cash_flow") or payload.get("income_statement")
        ):
            return payload
    return None


def library_screen_ttm_from_financials(financials: dict[str, Any] | None) -> float | None:
    """Yahoo trailing FCF from ``financials_annual.json`` when the screen row omitted ``free_cashflow``."""
    if not financials:
        return None
    stored = financials.get("cashflow_metrics")
    if isinstance(stored, dict) and stored:
        metrics = stored
    else:
        from value_investor.research.ingest import extract_cashflow_metrics_from_annual_financials

        metrics = extract_cashflow_metrics_from_annual_financials(financials)
    if metrics.get("ttm_cashflow_suppressed"):
        return None
    return _float_or_none(metrics.get("free_cashflow_ttm"))


def compute_filing_aligned_fcf(financials: dict[str, Any]) -> tuple[float | None, str | None]:
    """Latest reported-year FCF as OCF plus capital expenditure (CapEx is negative in Yahoo)."""
    cash_flow = financials.get("cash_flow") or {}
    if not cash_flow:
        return None, None

    years = _sorted_financial_years(cash_flow)
    if not years:
        return None, None

    fiscal_year = years[0]
    year_rows = cash_flow.get(fiscal_year) or {}
    aligned = _filing_aligned_fcf_from_year_rows(year_rows)
    if aligned is not None:
        return aligned, fiscal_year

    metrics = extract_cashflow_metrics_from_annual_financials(financials)
    fallback = metrics.get("free_cashflow")
    if fallback is not None:
        return float(fallback), fiscal_year
    return None, None


def _currency_symbol_to_code(symbol: str) -> str:
    if symbol == "£":
        return "GBP"
    if symbol in ("$", ""):
        return "USD"
    if symbol == "€":
        return "EUR"
    return "USD"


def _ticker_reporting_currency(ticker: str) -> str:
    return "GBP" if ticker.strip().upper().endswith(".L") else "USD"


def _normalize_fcf_to_usd(value: float, currency: str | None) -> float:
    code = (currency or "USD").upper()
    rate = _FX_TO_USD.get(code, 1.0)
    return float(value) * rate


def _parse_company_adjusted_amount(raw: str) -> float | None:
    try:
        amount = float(raw.replace(",", ""))
    except (TypeError, ValueError):
        return None
    if amount == 0:
        return 0.0
    return amount * 1_000_000.0


def parse_company_adjusted_fcf(
    text: str, *, default_currency: str = "GBP"
) -> tuple[float | None, str | None]:
    """Parse management adjusted FCF (absolute value) and currency from filing prose."""
    if not text:
        return None, None

    for pattern in _COMPANY_ADJUSTED_FCF_RES:
        match = pattern.search(text)
        if not match:
            continue
        groups = match.groups()
        if len(groups) == 2:
            currency = _currency_symbol_to_code(str(groups[0] or "")) or default_currency
            amount = _parse_company_adjusted_amount(str(groups[1]))
        else:
            currency = default_currency
            amount = _parse_company_adjusted_amount(str(groups[0]))
        if amount is not None:
            return amount, currency
    return None, None


def load_filing_bodies_for_ticker(
    ticker: str,
    *,
    output_dir: Path | None = None,
) -> list[str]:
    """Load all cached filing body texts for ``ticker`` when indexed."""
    bodies: list[str] = []
    for index_path in _filings_index_candidates(ticker, output_dir):
        resolved = resolve_json_path(index_path)
        if resolved is None:
            continue
        try:
            payload = read_json(resolved)
        except (OSError, ValueError, TypeError):
            continue
        if not isinstance(payload, dict):
            continue

        for row in payload.get("filings") or []:
            if not isinstance(row, dict) or not row.get("has_body"):
                continue
            body_path = _resolve_filing_body_path(row.get("body_path"))
            if body_path is None:
                continue
            try:
                body = body_path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if body.strip():
                bodies.append(body)
    return bodies


def _fcf_bridge_candidates(ticker: str, output_dir: Path | None = None) -> list[Path]:
    ticker = ticker.strip().upper()
    candidates: list[Path] = []
    if output_dir is not None:
        candidates.append(Path(output_dir) / "research" / ticker / "sources" / "fcf_bridge.json")
    for root in _RESEARCH_ROOTS:
        candidates.append(root / ticker / "sources" / "fcf_bridge.json")
    return candidates


def load_fcf_bridge(ticker: str, *, output_dir: Path | None = None) -> dict[str, Any] | None:
    """Load a reviewed ``fcf_bridge.json`` policy artifact when present."""
    for path in _fcf_bridge_candidates(ticker, output_dir):
        resolved = resolve_json_path(path)
        if resolved is None:
            continue
        try:
            payload = read_json(resolved)
        except (OSError, ValueError, TypeError):
            continue
        if isinstance(payload, dict) and payload.get("ticker"):
            return payload
    return None


def _annual_period_label(period: str | None) -> bool:
    text = str(period or "").strip().lower()
    return any(token in text for token in ("annual", "full", "fy", "year-end", "year_end"))


def extract_company_adjusted_fcf_for_ticker(
    ticker: str,
    *,
    output_dir: Path | None = None,
    fiscal_year: str | None = None,
) -> tuple[float | None, str | None]:
    """Return company-adjusted FCF from bridge policy, RNS prose, then IR tables.

    Period lock: prefer reviewed annual bridge / annual prose. Interim figures are used
    only when no annual source exists. When ``fiscal_year`` is provided, a reviewed
    bridge for another year is ignored.
    """
    default_currency = _ticker_reporting_currency(ticker)
    bridge = load_fcf_bridge(ticker, output_dir=output_dir)
    if bridge and bridge.get("resolved"):
        bridge_year = str(bridge.get("fiscal_year") or "") or None
        if fiscal_year is None or bridge_year is None or bridge_year == str(fiscal_year):
            amount = bridge.get("company_adjusted")
            if amount is None and bridge.get("policy_basis") == "company_adjusted":
                amount = bridge.get("policy_fcf")
            if isinstance(amount, (int, float)):
                currency = str(bridge.get("currency") or default_currency)
                return float(amount), currency

    for body in _iter_filing_bodies(ticker, output_dir=output_dir, periods=("annual",)):
        amount, currency = parse_company_adjusted_fcf(body, default_currency=default_currency)
        if amount is not None:
            return amount, currency or default_currency

    bridge_amount, bridge_currency = extract_company_adjusted_fcf_from_reconciliation_bridges(
        ticker,
        output_dir=output_dir,
        prefer_annual=True,
    )
    if bridge_amount is not None:
        return bridge_amount, bridge_currency or default_currency

    for body in _iter_filing_bodies(ticker, output_dir=output_dir, periods=("interim",)):
        amount, currency = parse_company_adjusted_fcf(body, default_currency=default_currency)
        if amount is not None:
            return amount, currency or default_currency
    return None, None


def extract_company_adjusted_fcf_from_annual_filing_bodies(
    ticker: str,
    *,
    output_dir: Path | None = None,
) -> tuple[float | None, str | None]:
    """Return company-adjusted FCF from the newest annual filing body that exposes it."""
    default_currency = _ticker_reporting_currency(ticker)
    for body in _iter_filing_bodies(ticker, output_dir=output_dir, periods=("annual",)):
        amount, currency = parse_company_adjusted_fcf(body, default_currency=default_currency)
        if amount is not None:
            return amount, currency or default_currency
    return None, None


def bind_overlay_fcf_to_filing_year_company_adjusted(
    bundle: dict[str, Any],
    *,
    ticker: str,
    fiscal_year: str | None,
    output_dir: Path | None = None,
) -> dict[str, Any]:
    """Rebind overlay FCF numerators to filing-year prose or divisional IR totals when lagging."""
    if fiscal_year is None:
        return bundle

    filing_amount, filing_currency = extract_company_adjusted_fcf_from_annual_filing_bodies(
        ticker,
        output_dir=output_dir,
    )
    if filing_amount is None:
        filing_amount, filing_currency = extract_company_adjusted_fcf_from_reconciliation_bridges(
            ticker,
            output_dir=output_dir,
            prefer_annual=True,
        )
    if filing_amount is None:
        return bundle

    snapshot_amount = _float_or_none(bundle.get("company_adjusted"))
    if snapshot_amount is not None and not fcf_within_company_tolerance(
        filing_amount,
        snapshot_amount,
        filing_currency=filing_currency,
        company_adjusted_currency=bundle.get("company_adjusted_currency"),
        threshold=FCF_MAJORITY_AGREE_THRESHOLD,
    ):
        bundle["company_adjusted_stale_year"] = True
        bundle["company_adjusted_snapshot"] = snapshot_amount

    bundle["company_adjusted"] = filing_amount
    bundle["company_adjusted_currency"] = filing_currency
    bundle["company_adjusted_filing_year"] = str(fiscal_year)

    policy_basis = str(bundle.get("policy_basis") or "")
    if policy_basis == "company_adjusted" and isinstance(bundle.get("policy_fcf"), (int, float)):
        bundle["policy_fcf"] = filing_amount
    return bundle


def build_fcf_basis_registry(fcf_bundle: dict[str, Any]) -> dict[str, Any]:
    """Structured filing / screen TTM / company-adjusted selection for exports and overlays."""
    policy_basis = str(fcf_bundle.get("policy_basis") or "").strip() or None
    policy_fcf = _float_or_none(fcf_bundle.get("policy_fcf"))
    canonical = _float_or_none(fcf_bundle.get("canonical"))
    source = str(fcf_bundle.get("source") or "")
    # Bridge/auto policy already stamped ``canonical``; prefer it over live
    # ``policy_fcf`` which may have been refreshed from RNS prose mid-reconcile.
    if source.startswith("policy_") and canonical is not None:
        selected_fcf = canonical
    else:
        selected_fcf = policy_fcf if policy_fcf is not None else canonical
    selected_basis = policy_basis
    if selected_basis is None and selected_fcf is not None:
        if source.startswith("policy_"):
            selected_basis = source.removeprefix("policy_")
        elif source.endswith("_filing_aligned") or source == "auto_fallback_filing_aligned":
            selected_basis = "filing_aligned"
        elif source.endswith("_company_adjusted"):
            selected_basis = "company_adjusted"
        elif "screen_ttm" in source:
            selected_basis = "screen_ttm"

    registry = {
        "selected_basis": selected_basis,
        "selected_fcf": selected_fcf,
        "primary_fcf": _float_or_none(fcf_bundle.get("primary_fcf")),
        "primary_fcf_basis": fcf_bundle.get("primary_fcf_basis"),
        "filing_aligned": _float_or_none(fcf_bundle.get("filing_aligned")),
        "screen_ttm": _float_or_none(fcf_bundle.get("screen_ttm")),
        "company_adjusted": _float_or_none(fcf_bundle.get("company_adjusted")),
        "screen_ttm_unverified": bool(fcf_bundle.get("screen_ttm_unverified")),
        "company_adjusted_stale_year": bool(fcf_bundle.get("company_adjusted_stale_year")),
        "fiscal_year": fcf_bundle.get("fiscal_year"),
        "currency": fcf_bundle.get("currency"),
        "selection_source": fcf_bundle.get("source"),
        "bridge_resolved": bool(fcf_bundle.get("bridge_resolved")),
        "auto_policy_method": fcf_bundle.get("auto_policy_method"),
    }
    primary = registry.get("primary_fcf")
    primary_basis = registry.get("primary_fcf_basis")
    if primary is not None and primary_basis:
        registry["selected_fcf"] = float(primary)
        registry["selected_basis"] = str(primary_basis)
    else:
        filing_precedence, filing_basis = fcf_filing_precedence_when_majority_discarded_filing(
            filing_aligned=registry.get("filing_aligned"),
            screen_ttm=registry.get("screen_ttm"),
            auto_policy={
                "resolved": bool(fcf_bundle.get("auto_policy_resolved")),
                "discarded": list(fcf_bundle.get("auto_policy_discarded") or []),
            },
        )
        if filing_precedence is not None and filing_basis:
            registry["selected_fcf"] = filing_precedence
            registry["selected_basis"] = filing_basis
    return registry


def finalize_fcf_basis_bundle(bundle: dict[str, Any]) -> dict[str, Any]:
    """Attach the basis registry; fill canonical only when policy has not already stamped it."""
    out = dict(bundle)
    registry = build_fcf_basis_registry(out)
    selected = registry.get("selected_fcf")
    source = str(out.get("source") or "")
    if (
        selected is not None
        and out.get("canonical") is None
        and (out.get("bridge_resolved") or out.get("auto_policy_resolved"))
        and not source.startswith("policy_")
    ):
        out["canonical"] = float(selected)
    # Keep registry selected_fcf aligned with the final canonical when present.
    if out.get("canonical") is not None:
        registry = dict(registry)
        registry["selected_fcf"] = float(out["canonical"])
        if registry.get("selected_basis") is None and source.startswith("policy_"):
            registry["selected_basis"] = source.removeprefix("policy_") or None
    out["fcf_basis_registry"] = registry
    return out


def fcf_basis_values_diverge(
    left: float | None,
    right: float | None,
    *,
    left_currency: str | None = None,
    right_currency: str | None = None,
    threshold: float = FCF_DIVERGENCE_THRESHOLD,
    sign_min_abs: float = FCF_SIGN_DIVERGENCE_MIN_ABS,
) -> bool:
    """True when two FCF bases differ by >50% or >$50m/£50m after USD normalisation."""
    if left is None or right is None:
        return False
    left_usd = _normalize_fcf_to_usd(float(left), left_currency)
    right_usd = _normalize_fcf_to_usd(float(right), right_currency)
    return fcf_values_diverge(
        left_usd,
        right_usd,
        threshold=threshold,
        sign_min_abs=sign_min_abs,
    )


def fcf_basis_divergence_flagged(
    *,
    filing_aligned: float | None,
    screen_ttm: float | None,
    company_adjusted: float | None,
    filing_currency: str = "USD",
    company_adjusted_currency: str | None = None,
) -> bool:
    """Auto-flag when any available FCF basis pair exceeds divergence thresholds."""
    pairs: list[tuple[float | None, str | None, float | None, str | None]] = [
        (filing_aligned, filing_currency, screen_ttm, filing_currency),
        (filing_aligned, filing_currency, company_adjusted, company_adjusted_currency),
        (screen_ttm, filing_currency, company_adjusted, company_adjusted_currency),
    ]
    return any(
        fcf_basis_values_diverge(a, b, left_currency=curr_a, right_currency=curr_b)
        for a, curr_a, b, curr_b in pairs
    )


def fcf_within_company_tolerance(
    canonical: float | None,
    company_adjusted: float | None,
    *,
    filing_currency: str = "USD",
    company_adjusted_currency: str | None = None,
    threshold: float = FCF_YIELD_COMPANY_TOLERANCE,
) -> bool:
    """True when canonical FCF is within ``threshold`` of the company filing definition."""
    if canonical is None or company_adjusted is None:
        return False
    left_usd = _normalize_fcf_to_usd(float(canonical), filing_currency)
    right_usd = _normalize_fcf_to_usd(float(company_adjusted), company_adjusted_currency)
    if left_usd == right_usd:
        return True
    abs_gap = abs(left_usd - right_usd)
    denominator = max(abs(left_usd), abs(right_usd))
    if denominator == 0:
        return False
    return abs_gap / denominator <= threshold


def fcf_company_filing_magnitude_ratio(
    left: float | None,
    right: float | None,
) -> float | None:
    """Return max(|left|, |right|) / min when both are non-zero (same-currency FCF bases)."""
    if left is None or right is None:
        return None
    if isinstance(left, float) and pd.isna(left):
        return None
    if isinstance(right, float) and pd.isna(right):
        return None
    a, b = abs(float(left)), abs(float(right))
    if min(a, b) <= 0:
        return None
    return max(a, b) / min(a, b)


def fcf_company_filing_yield_family_suppressed(
    *,
    filing_aligned: float | None,
    company_adjusted: float | None,
    min_ratio: float = FCF_COMPANY_FILING_YIELD_SUPPRESS_MIN_RATIO,
) -> bool:
    """True when filing-scale FCF and company APM FCF differ by ~5× or more (FGP FY2026)."""
    ratio = fcf_company_filing_magnitude_ratio(filing_aligned, company_adjusted)
    return ratio is not None and ratio >= min_ratio


def fcf_yield_on_company_when_filing_much_larger(
    *,
    canonical: float | None,
    filing_aligned: float | None,
    company_adjusted: float | None,
    filing_currency: str = "USD",
    company_adjusted_currency: str | None = None,
    min_ratio: float = FCF_COMPANY_FILING_YIELD_SUPPRESS_MIN_RATIO,
) -> bool:
    """Fail-closed when FCF Yield uses company-adjusted FCF but filing OCF−CapEx is ~5× larger."""
    if not fcf_company_filing_yield_family_suppressed(
        filing_aligned=filing_aligned,
        company_adjusted=company_adjusted,
        min_ratio=min_ratio,
    ):
        return False
    if canonical is None:
        return True
    return fcf_within_company_tolerance(
        canonical,
        company_adjusted,
        filing_currency=filing_currency,
        company_adjusted_currency=company_adjusted_currency,
    )


def fcf_three_way_yield_basis_unresolved(
    *,
    filing_aligned: float | None,
    screen_ttm: float | None,
    company_adjusted: float | None,
    filing_currency: str = "USD",
    company_adjusted_currency: str | None = None,
) -> bool:
    """True when filing vs screen and company KPI disagree (SBRY-style, not FGP Yahoo=filing)."""
    if filing_aligned is None or screen_ttm is None or company_adjusted is None:
        return False
    if not fcf_basis_values_diverge(
        filing_aligned,
        screen_ttm,
        left_currency=filing_currency,
        right_currency=filing_currency,
        threshold=FCF_UNIVERSE_DIVERGENCE_THRESHOLD,
    ):
        return False
    return fcf_universe_divergence_flagged(
        filing_aligned=filing_aligned,
        screen_ttm=screen_ttm,
        company_adjusted=company_adjusted,
        filing_currency=filing_currency,
        company_adjusted_currency=company_adjusted_currency,
    )


def fcf_two_way_yield_basis_unresolved(
    *,
    filing_aligned: float | None,
    screen_ttm: float | None,
    filing_currency: str = "USD",
) -> bool:
    """True when filing/Yahoo FCF and screen TTM disagree (BT-A.L-style, no company KPI)."""
    if filing_aligned is None or screen_ttm is None:
        return False
    return fcf_universe_divergence_flagged(
        filing_aligned=filing_aligned,
        screen_ttm=screen_ttm,
        company_adjusted=None,
        filing_currency=filing_currency,
        company_adjusted_currency=None,
    ) or fcf_filing_screen_mismatch(
        filing_aligned=filing_aligned,
        screen_ttm=screen_ttm,
    )


def fcf_yield_pass_suppressed(
    *,
    divergence_flagged: bool,
    canonical: float | None,
    company_adjusted: float | None,
    company_adjusted_currency: str | None = None,
    filing_currency: str = "USD",
    fcf_yield_unit_fx_error: bool = False,
    fcf_divergence_flagged: bool = False,
    fcf_definition_divergence: bool = False,
    filing_aligned: float | None = None,
    screen_ttm: float | None = None,
) -> bool:
    """True when FCF Yield pass should be suppressed due to basis divergence."""
    if fcf_yield_unit_fx_error:
        return True
    if fcf_three_way_yield_basis_unresolved(
        filing_aligned=filing_aligned,
        screen_ttm=screen_ttm,
        company_adjusted=company_adjusted,
        filing_currency=filing_currency,
        company_adjusted_currency=company_adjusted_currency,
    ):
        return True
    if fcf_two_way_yield_basis_unresolved(
        filing_aligned=filing_aligned,
        screen_ttm=screen_ttm,
        filing_currency=filing_currency,
    ):
        return True
    if fcf_yield_on_company_when_filing_much_larger(
        canonical=canonical,
        filing_aligned=filing_aligned,
        company_adjusted=company_adjusted,
        filing_currency=filing_currency,
        company_adjusted_currency=company_adjusted_currency,
    ):
        return True
    basis_unresolved = fcf_definition_divergence or fcf_divergence_flagged or divergence_flagged
    if not basis_unresolved:
        return False
    if company_adjusted is None:
        return True
    return not fcf_within_company_tolerance(
        canonical,
        company_adjusted,
        filing_currency=filing_currency,
        company_adjusted_currency=company_adjusted_currency,
    )


def high_dividend_yield_pass_suppressed(
    *,
    filing_aligned: float | None,
    screen_ttm: float | None,
    company_adjusted: float | None,
    filing_currency: str = "USD",
    company_adjusted_currency: str | None = None,
    fcf_definition_divergence: bool = False,
) -> bool:
    """Fail-closed on High Dividend Yield when FCF bases disagree without labelled cover."""
    if fcf_three_way_yield_basis_unresolved(
        filing_aligned=filing_aligned,
        screen_ttm=screen_ttm,
        company_adjusted=company_adjusted,
        filing_currency=filing_currency,
        company_adjusted_currency=company_adjusted_currency,
    ):
        return True
    if fcf_two_way_yield_basis_unresolved(
        filing_aligned=filing_aligned,
        screen_ttm=screen_ttm,
        filing_currency=filing_currency,
    ):
        return True
    if fcf_company_filing_yield_family_suppressed(
        filing_aligned=filing_aligned,
        company_adjusted=company_adjusted,
    ):
        return True
    return bool(fcf_definition_divergence)


def fcf_basis_definition_divergence(
    *,
    operating_cashflow: float | None,
    operating_cashflow_gross: float | None,
    filing_aligned: float | None,
    screen_ttm: float | None,
    company_adjusted: float | None,
    filing_currency: str = "USD",
    company_adjusted_currency: str | None = None,
) -> bool:
    """True when OCF definitions or FCF basis triplets disagree beyond policy thresholds."""
    if ocf_definition_diverges(operating_cashflow, operating_cashflow_gross):
        return True
    return fcf_universe_divergence_flagged(
        filing_aligned=filing_aligned,
        screen_ttm=screen_ttm,
        company_adjusted=company_adjusted,
        filing_currency=filing_currency,
        company_adjusted_currency=company_adjusted_currency,
    )


def _largest_fcf_reference_usd(
    *,
    filing_aligned: float | None,
    screen_ttm: float | None,
    company_adjusted: float | None,
    canonical: float | None,
    filing_currency: str = "USD",
    company_adjusted_currency: str | None = None,
) -> float | None:
    best: float | None = None
    for value, currency in (
        (filing_aligned, filing_currency),
        (screen_ttm, filing_currency),
        (company_adjusted, company_adjusted_currency or filing_currency),
        (canonical, filing_currency),
    ):
        if value is None:
            continue
        usd = abs(_normalize_fcf_to_usd(float(value), currency))
        if best is None or usd > best:
            best = usd
    return best


def fcf_yield_unit_fx_error_detected(
    *,
    screen_ttm: float | None,
    market_cap: float | None,
    filing_aligned: float | None = None,
    company_adjusted: float | None = None,
    canonical: float | None = None,
    filing_currency: str = "GBP",
    company_adjusted_currency: str | None = None,
) -> bool:
    """Fail-closed when implied screen yield is ~0.1% but filing-scale FCF is £100m+."""
    if screen_ttm is None or market_cap is None or float(market_cap) <= 0:
        return False
    implied_yield = float(screen_ttm) / float(market_cap)
    if implied_yield > FCF_YIELD_UNIT_ERROR_MAX_IMPLIED_YIELD:
        return False
    reference_usd = _largest_fcf_reference_usd(
        filing_aligned=filing_aligned,
        screen_ttm=screen_ttm,
        company_adjusted=company_adjusted,
        canonical=canonical,
        filing_currency=filing_currency,
        company_adjusted_currency=company_adjusted_currency,
    )
    min_reference_usd = _normalize_fcf_to_usd(
        FCF_YIELD_UNIT_ERROR_MIN_CANONICAL_GBP,
        "GBP",
    )
    if reference_usd is None or reference_usd < min_reference_usd:
        return False
    screen_usd = abs(_normalize_fcf_to_usd(float(screen_ttm), filing_currency))
    return screen_usd < reference_usd * 0.5


def _append_failed_criterion(existing: Any, message: str) -> list[str]:
    if isinstance(existing, list):
        failed = [str(item) for item in existing]
    elif isinstance(existing, str) and existing.strip():
        try:
            parsed = ast.literal_eval(existing)
            failed = [str(item) for item in parsed] if isinstance(parsed, list) else []
        except (SyntaxError, ValueError):
            failed = [existing]
    else:
        failed = []
    if message not in failed:
        failed.append(message)
    return failed


def suppress_fcf_yield_passes(
    model_results: pd.DataFrame,
    universe: pd.DataFrame,
    *,
    output_dir: Path | None = None,
) -> pd.DataFrame:
    """Fail-closed FCF-yield-dependent screens when FCF basis reconciliation diverges.

    Suppresses ``fcf_yield``, ``composite_value``, and ``quality_value`` when filing-aligned
    FCF disagrees materially with screen TTM (or broader basis predicates fire).
    """
    if model_results.empty or universe.empty:
        return model_results

    out = model_results.copy()
    for _, urow in universe.iterrows():
        ticker = str(urow["ticker"])
        screen_ttm = screen_ttm_from_row(urow)
        bundle = reconcile_fcf_for_ticker(
            ticker,
            screen_ttm=screen_ttm,
            output_dir=output_dir,
        )
        unit_fx_error = bool(urow.get("fcf_yield_unit_fx_error"))
        filing_currency = str(bundle.get("currency") or "USD")
        definition = bool(urow.get("fcf_definition_divergence")) or bool(
            bundle.get("fcf_definition_divergence")
        )
        if not fcf_yield_pass_suppressed(
            divergence_flagged=bool(bundle.get("divergence_flagged")),
            canonical=bundle.get("canonical"),
            company_adjusted=bundle.get("company_adjusted"),
            company_adjusted_currency=bundle.get("company_adjusted_currency"),
            filing_currency=filing_currency,
            fcf_yield_unit_fx_error=unit_fx_error,
            fcf_divergence_flagged=bool(bundle.get("fcf_divergence_flagged")),
            fcf_definition_divergence=definition,
            filing_aligned=bundle.get("filing_aligned"),
            screen_ttm=screen_ttm,
        ):
            continue

        mask = (
            (out["ticker"] == ticker)
            & (out["model_id"].isin(FCF_YIELD_DEPENDENT_MODEL_IDS))
            & (out["passed"] == True)  # noqa: E712
        )
        if not mask.any():
            continue
        out.loc[mask, "passed"] = False
        if unit_fx_error:
            failure_message = "FCF basis reconciliation: screen FCF implies unit/FX error vs filing-scale cash flow"
        else:
            failure_message = (
                "FCF basis reconciliation: filing-aligned FCF diverges from screen TTM "
                "(yield-dependent screen capped)"
            )
        for index in out.index[mask]:
            out.at[index, "failed_criteria"] = _append_failed_criterion(
                out.at[index, "failed_criteria"],
                failure_message,
            )
    return out


def suppress_high_dividend_yield_passes(
    model_results: pd.DataFrame,
    universe: pd.DataFrame,
    *,
    output_dir: Path | None = None,
) -> pd.DataFrame:
    """Flip High Dividend Yield passes when FCF basis triplet is unresolved."""
    if model_results.empty or universe.empty:
        return model_results

    out = model_results.copy()
    for _, urow in universe.iterrows():
        ticker = str(urow["ticker"])
        screen_ttm = screen_ttm_from_row(urow)
        bundle = reconcile_fcf_for_ticker(
            ticker,
            screen_ttm=screen_ttm,
            output_dir=output_dir,
        )
        definition = bool(urow.get("fcf_definition_divergence")) or bool(
            bundle.get("fcf_definition_divergence")
        )
        filing_currency = str(bundle.get("currency") or "USD")
        if not high_dividend_yield_pass_suppressed(
            filing_aligned=bundle.get("filing_aligned"),
            screen_ttm=screen_ttm,
            company_adjusted=bundle.get("company_adjusted"),
            filing_currency=filing_currency,
            company_adjusted_currency=bundle.get("company_adjusted_currency"),
            fcf_definition_divergence=definition,
        ):
            continue

        mask = (
            (out["ticker"] == ticker)
            & (out["model_id"].isin(DIVIDEND_FCF_BASIS_SUPPRESS_MODEL_IDS))
            & (out["passed"] == True)  # noqa: E712
        )
        if not mask.any():
            continue
        out.loc[mask, "passed"] = False
        failure_message = (
            "Dividend yield suppressed: FCF basis unresolved "
            "(state filing vs screen TTM and buyback-inclusive cover)"
        )
        for index in out.index[mask]:
            out.at[index, "failed_criteria"] = _append_failed_criterion(
                out.at[index, "failed_criteria"],
                failure_message,
            )
    return out


def _earnings_growth_values_match(left: float | None, right: float | None) -> bool:
    if left is None or right is None:
        return False
    if isinstance(left, float) and pd.isna(left):
        return False
    if isinstance(right, float) and pd.isna(right):
        return False
    return abs(float(left) - float(right)) <= max(1e-9, abs(float(right)) * 1e-6)


def resolve_statutory_earnings_growth(row: pd.Series) -> float | None:
    """Prefer filing basic-EPS YoY growth over Yahoo statutory earnings growth."""
    basic = row.get("basic_eps_growth_pct")
    if basic is not None and not (isinstance(basic, float) and pd.isna(basic)):
        return float(basic)
    statutory = row.get("earnings_growth")
    if statutory is None or (isinstance(statutory, float) and pd.isna(statutory)):
        return None
    return float(statutory)


def resolve_statutory_earnings_growth_source(row: pd.Series) -> str | None:
    """Label which inputs supplied ``statutory_earnings_growth_pct``."""
    basic = row.get("basic_eps_growth_pct")
    if basic is not None and not (isinstance(basic, float) and pd.isna(basic)):
        return EARNINGS_GROWTH_SOURCE_FILING_BASIC
    statutory = row.get("earnings_growth")
    if statutory is None or (isinstance(statutory, float) and pd.isna(statutory)):
        return None
    return EARNINGS_GROWTH_SOURCE_YAHOO_STATUTORY


def resolve_model_earnings_growth(row: pd.Series) -> float | None:
    """Prefer filing-body adjusted- or basic-EPS growth over Yahoo screen TTM earnings growth."""
    adjusted = row.get("adjusted_eps_growth_pct")
    if adjusted is not None and not (isinstance(adjusted, float) and pd.isna(adjusted)):
        return float(adjusted)
    basic = row.get("basic_eps_growth_pct")
    if basic is not None and not (isinstance(basic, float) and pd.isna(basic)):
        return float(basic)
    screen = row.get("earnings_growth_screen_ttm")
    if screen is not None and not (isinstance(screen, float) and pd.isna(screen)):
        return float(screen)
    statutory = row.get("earnings_growth")
    if statutory is None or (isinstance(statutory, float) and pd.isna(statutory)):
        return None
    return float(statutory)


def resolve_model_earnings_growth_source(row: pd.Series) -> str | None:
    """Label which inputs supplied ``model_earnings_growth_pct`` / Lynch PEG model growth."""
    adjusted = row.get("adjusted_eps_growth_pct")
    if adjusted is not None and not (isinstance(adjusted, float) and pd.isna(adjusted)):
        return EARNINGS_GROWTH_SOURCE_FILING_ADJUSTED
    basic = row.get("basic_eps_growth_pct")
    if basic is not None and not (isinstance(basic, float) and pd.isna(basic)):
        return EARNINGS_GROWTH_SOURCE_FILING_BASIC
    screen = row.get("earnings_growth_screen_ttm")
    if screen is not None and not (isinstance(screen, float) and pd.isna(screen)):
        return EARNINGS_GROWTH_SOURCE_YAHOO_SCREEN_TTM
    statutory = row.get("earnings_growth")
    if statutory is None or (isinstance(statutory, float) and pd.isna(statutory)):
        return None
    return EARNINGS_GROWTH_SOURCE_YAHOO_STATUTORY


def resolve_earnings_growth_pct_source(row: pd.Series) -> str | None:
    """Provenance for ``earnings_growth`` exported as ``screening_inputs.earnings_growth_pct``."""
    explicit = row.get("earnings_growth_pct_source")
    if explicit is not None and not (isinstance(explicit, float) and pd.isna(explicit)):
        return str(explicit)
    growth = _float_or_none(row.get("earnings_growth"))
    if growth is None:
        return None
    screen = _float_or_none(row.get("earnings_growth_screen_ttm"))
    if screen is not None and _earnings_growth_values_match(growth, screen):
        return EARNINGS_GROWTH_SOURCE_YAHOO_SCREEN_TTM
    model_growth = resolve_model_earnings_growth(row)
    if model_growth is not None and _earnings_growth_values_match(growth, model_growth):
        return resolve_model_earnings_growth_source(row)
    return EARNINGS_GROWTH_SOURCE_YAHOO_STATUTORY


def _fcf_relative_gap(left: float, right: float) -> float:
    denom = max(abs(left), abs(right), 1.0)
    return abs(left - right) / denom


def _fcf_sources_agree(
    left: float | None,
    right: float | None,
    *,
    threshold: float = FCF_MAJORITY_AGREE_THRESHOLD,
) -> bool:
    if left is None or right is None:
        return False
    return _fcf_relative_gap(float(left), float(right)) <= threshold


def pick_fcf_majority_policy(
    *,
    screen_ttm: float | None,
    filing_aligned: float | None,
    company_adjusted: float | None,
    agree_threshold: float = FCF_MAJORITY_AGREE_THRESHOLD,
) -> dict[str, Any]:
    """Discard the FCF outlier among screen / filing / company-adjusted.

    When a pairwise majority agrees within ``agree_threshold``, use that pair
    (prefer company-adjusted, then filing-aligned, never lone Yahoo TTM).
    Pair checks are ordered so company+filing beats company+screen beats
    filing+screen — no transitive bridging through a middle value.
    When pairs disagree or the third source is missing, fall back to official
    filing-aligned OCF−CapEx. Screen TTM alone is used only when no filing or
    company-adjusted figure exists.
    """
    sources: dict[str, float] = {}
    if company_adjusted is not None:
        sources["company_adjusted"] = float(company_adjusted)
    if filing_aligned is not None:
        sources["filing_aligned"] = float(filing_aligned)
    if screen_ttm is not None:
        sources["screen_ttm"] = float(screen_ttm)

    if not sources:
        return {
            "resolved": False,
            "policy_fcf": None,
            "policy_basis": None,
            "method": "none",
            "cluster": [],
            "discarded": [],
        }

    names = list(sources.keys())
    # Prefer non-TTM pairs first so Yahoo never wins a 2-of-3 alone.
    agreeing_pairs = (
        ("company_adjusted", "filing_aligned"),
        ("company_adjusted", "screen_ttm"),
        ("filing_aligned", "screen_ttm"),
    )
    for left, right in agreeing_pairs:
        if left not in sources or right not in sources:
            continue
        if not _fcf_sources_agree(sources[left], sources[right], threshold=agree_threshold):
            continue
        cluster = {left, right}
        for preferred in _FCF_MAJORITY_PREFERENCE:
            if preferred in cluster:
                discarded = sorted(set(names) - cluster)
                return {
                    "resolved": True,
                    "policy_fcf": sources[preferred],
                    "policy_basis": preferred,
                    "method": "majority_discard_outlier",
                    "cluster": sorted(cluster),
                    "discarded": discarded,
                }

    if filing_aligned is not None:
        discarded = sorted(name for name in names if name != "filing_aligned")
        return {
            "resolved": True,
            "policy_fcf": float(filing_aligned),
            "policy_basis": "filing_aligned",
            "method": "fallback_filing_aligned",
            "cluster": ["filing_aligned"],
            "discarded": discarded,
        }

    if company_adjusted is not None:
        return {
            "resolved": True,
            "policy_fcf": float(company_adjusted),
            "policy_basis": "company_adjusted",
            "method": "fallback_company_adjusted",
            "cluster": ["company_adjusted"],
            "discarded": sorted(name for name in names if name != "company_adjusted"),
        }

    return {
        "resolved": True,
        "policy_fcf": float(screen_ttm) if screen_ttm is not None else None,
        "policy_basis": "screen_ttm",
        "method": "fallback_screen_ttm",
        "cluster": ["screen_ttm"] if screen_ttm is not None else [],
        "discarded": [],
    }


def reconcile_fcf(
    *,
    screen_ttm: float | None,
    financials: dict[str, Any] | None = None,
    company_adjusted: float | None = None,
    company_adjusted_currency: str | None = None,
    filing_currency: str | None = None,
    policy_fcf: float | None = None,
    policy_basis: str | None = None,
    bridge_resolved: bool = False,
    screen_ttm_unverified: bool = False,
    screen_ttm_for_policy: float | None = None,
    filing_aligned_override: float | None = None,
    filing_aligned_source: str | None = None,
    fiscal_year_override: str | None = None,
) -> dict[str, Any]:
    """
    Pick one canonical FCF from screen TTM, company-adjusted, and filing OCF−CapEx.

    Priority: reviewed human bridge policy; else deterministic majority among the
    three bases (discard outlier) with filing-aligned fallback; else cashflow
    metrics / screen TTM. Surfaces all bases plus divergence flags.

    ``filing_aligned_override`` feeds an alternate filing_aligned figure (e.g. SEC
    companyfacts OCF − PP&E) into the same majority / fallback path. Live call sites
    omit it so Yahoo annual cash-flow remains the default; the L546 observe twin
    uses the override with ``influences_live=false``.
    """
    cashflow_metrics = (
        extract_cashflow_metrics_from_annual_financials(financials) if financials else {}
    )
    filing_aligned, fiscal_year = (
        compute_filing_aligned_fcf(financials) if financials else (None, None)
    )
    resolved_filing_source = "yahoo_annual" if filing_aligned is not None else None
    if filing_aligned_override is not None:
        filing_aligned = float(filing_aligned_override)
        resolved_filing_source = str(filing_aligned_source or "override")
        if fiscal_year_override:
            fiscal_year = str(fiscal_year_override)
    if financials and screen_ttm_for_policy is None and not screen_ttm_unverified:
        bases = resolve_screen_ttm_bases(
            screen_ttm=screen_ttm,
            financials=financials,
            filing_aligned=filing_aligned,
            company_adjusted=company_adjusted,
        )
        screen_ttm = bases["screen_ttm"]
        screen_ttm_unverified = bool(bases["screen_ttm_unverified"])
        screen_ttm_for_policy = bases["screen_ttm_for_policy"]
    metrics_fcf = cashflow_metrics.get("free_cashflow")
    metrics_fcf = float(metrics_fcf) if metrics_fcf is not None else None
    currency = str(filing_currency or company_adjusted_currency or "USD")

    policy_screen_ttm = screen_ttm_for_policy if screen_ttm_unverified else screen_ttm

    auto_policy = pick_fcf_majority_policy(
        screen_ttm=policy_screen_ttm,
        filing_aligned=filing_aligned,
        company_adjusted=company_adjusted,
    )
    auto_policy_resolved = bool(
        auto_policy.get("resolved") and auto_policy.get("policy_fcf") is not None
    )

    if policy_fcf is not None and bridge_resolved:
        canonical = float(policy_fcf)
        source = f"policy_{policy_basis or 'fcf_bridge'}"
    elif auto_policy_resolved:
        basis = str(auto_policy.get("policy_basis") or "filing_aligned")
        method = str(auto_policy.get("method") or "auto")
        filing_precedence, filing_precedence_basis = (
            fcf_filing_precedence_when_majority_discarded_filing(
                filing_aligned=filing_aligned,
                screen_ttm=screen_ttm,
                auto_policy=auto_policy,
            )
        )
        if filing_precedence is not None:
            canonical = filing_precedence
            basis = filing_precedence_basis or "filing_aligned"
            source = "auto_filing_precedence_screen_mismatch"
        else:
            canonical = float(auto_policy["policy_fcf"])
            # Avoid redundant labels like auto_fallback_filing_aligned_filing_aligned.
            if method.startswith("fallback_"):
                source = f"auto_{method}"
            elif method == "majority_discard_outlier":
                source = f"auto_majority_{basis}"
            else:
                source = f"auto_{method}_{basis}"
        if basis == "company_adjusted":
            currency = str(company_adjusted_currency or currency)
        policy_fcf = canonical
        policy_basis = basis
    elif metrics_fcf is not None:
        canonical = metrics_fcf
        source = "cashflow_metrics"
    elif policy_screen_ttm is not None:
        canonical = float(policy_screen_ttm)
        source = "screen_ttm"
    elif screen_ttm is not None and not screen_ttm_unverified:
        canonical = float(screen_ttm)
        source = "screen_ttm"
    else:
        canonical = None
        source = "none"

    divergence_flagged = fcf_basis_divergence_flagged(
        filing_aligned=filing_aligned,
        screen_ttm=screen_ttm,
        company_adjusted=company_adjusted,
        filing_currency=currency,
        company_adjusted_currency=company_adjusted_currency,
    )
    fcf_divergence_flagged = fcf_universe_divergence_flagged(
        filing_aligned=filing_aligned,
        screen_ttm=screen_ttm,
        company_adjusted=company_adjusted,
        filing_currency=currency,
        company_adjusted_currency=company_adjusted_currency,
    )
    ttm_suppressed_mismatch = fcf_ttm_suppressed_screen_filing_mismatch_flagged(
        screen_ttm_unverified=screen_ttm_unverified,
        filing_aligned=filing_aligned,
        screen_ttm=screen_ttm,
        company_adjusted=company_adjusted,
        filing_currency=currency,
        company_adjusted_currency=company_adjusted_currency,
    )
    if ttm_suppressed_mismatch:
        fcf_divergence_flagged = True
    filing_screen_mismatch = (
        fcf_filing_screen_mismatch(
            filing_aligned=filing_aligned if filing_aligned is not None else canonical,
            screen_ttm=screen_ttm,
            divergence_flagged=divergence_flagged,
        )
        or ttm_suppressed_mismatch
    )

    snapshot_metrics = (
        {key: value for key, value in cashflow_metrics.items() if value is not None}
        if cashflow_metrics
        else None
    )

    fcf_definition_divergence = fcf_basis_definition_divergence(
        operating_cashflow=_float_or_none(cashflow_metrics.get("operating_cashflow")),
        operating_cashflow_gross=None,
        filing_aligned=filing_aligned,
        screen_ttm=screen_ttm,
        company_adjusted=company_adjusted,
        filing_currency=currency,
        company_adjusted_currency=company_adjusted_currency,
    )
    if ttm_suppressed_mismatch or filing_screen_mismatch or fcf_divergence_flagged:
        fcf_definition_divergence = True

    return {
        "canonical": canonical,
        "source": source,
        "screen_ttm": screen_ttm,
        "screen_ttm_unverified": bool(screen_ttm_unverified),
        "cashflow_metrics_free_cashflow": metrics_fcf,
        "filing_aligned": filing_aligned,
        "filing_aligned_source": resolved_filing_source,
        "company_adjusted": company_adjusted,
        "company_adjusted_currency": company_adjusted_currency,
        "divergence_flagged": divergence_flagged,
        "fcf_divergence_flagged": fcf_divergence_flagged,
        "fcf_definition_divergence": fcf_definition_divergence,
        "filing_screen_mismatch": filing_screen_mismatch,
        "ttm_suppressed_screen_filing_mismatch": ttm_suppressed_mismatch,
        "bridge_resolved": bool(bridge_resolved) or auto_policy_resolved,
        "auto_policy_resolved": auto_policy_resolved and not bridge_resolved,
        "auto_policy_method": auto_policy.get("method") if auto_policy_resolved else None,
        "auto_policy_cluster": list(auto_policy.get("cluster") or [])
        if auto_policy_resolved
        else [],
        "auto_policy_discarded": list(auto_policy.get("discarded") or [])
        if auto_policy_resolved
        else [],
        "policy_fcf": float(policy_fcf) if policy_fcf is not None else None,
        "policy_basis": policy_basis,
        "fiscal_year": fiscal_year,
        "currency": currency,
        "cashflow_metrics": snapshot_metrics,
    }


def reconcile_fcf_for_ticker(
    ticker: str,
    *,
    screen_ttm: float | None,
    output_dir: Path | None = None,
) -> dict[str, Any]:
    financials = load_cached_financials(ticker, output_dir=output_dir)
    filing_aligned_preview, fiscal_year = (
        compute_filing_aligned_fcf(financials) if financials else (None, None)
    )
    company_adjusted, company_adjusted_currency = extract_company_adjusted_fcf_for_ticker(
        ticker,
        output_dir=output_dir,
        fiscal_year=fiscal_year,
    )
    screen_bases = resolve_screen_ttm_bases(
        screen_ttm=screen_ttm,
        financials=financials,
        filing_aligned=filing_aligned_preview,
        company_adjusted=company_adjusted,
    )
    bridge = load_fcf_bridge(ticker, output_dir=output_dir)
    policy_fcf = None
    policy_basis = None
    bridge_resolved = False
    filing_currency = _ticker_reporting_currency(ticker)
    if bridge and bridge.get("resolved"):
        bridge_year = str(bridge.get("fiscal_year") or "") or None
        if fiscal_year is None or bridge_year is None or bridge_year == str(fiscal_year):
            bridge_resolved = True
            policy_basis = str(bridge.get("policy_basis") or "fcf_bridge")
            raw_policy = bridge.get("policy_fcf")
            if isinstance(raw_policy, (int, float)):
                policy_fcf = float(raw_policy)
            filing_currency = str(bridge.get("currency") or filing_currency)
            if company_adjusted is None and isinstance(
                bridge.get("company_adjusted"), (int, float)
            ):
                company_adjusted = float(bridge["company_adjusted"])
                company_adjusted_currency = filing_currency

    bundle = reconcile_fcf(
        screen_ttm=screen_bases["screen_ttm"],
        financials=financials,
        company_adjusted=company_adjusted,
        company_adjusted_currency=company_adjusted_currency,
        filing_currency=filing_currency,
        policy_fcf=policy_fcf,
        policy_basis=policy_basis,
        bridge_resolved=bridge_resolved,
        screen_ttm_unverified=bool(screen_bases["screen_ttm_unverified"]),
        screen_ttm_for_policy=screen_bases["screen_ttm_for_policy"],
    )
    if filing_aligned_preview is not None and bundle.get("filing_aligned") is None:
        bundle["filing_aligned"] = filing_aligned_preview
    if fiscal_year is not None and bundle.get("fiscal_year") is None:
        bundle["fiscal_year"] = fiscal_year
    bundle = bind_overlay_fcf_to_filing_year_company_adjusted(
        bundle,
        ticker=ticker,
        fiscal_year=fiscal_year,
        output_dir=output_dir,
    )
    stub_row = pd.Series(
        {
            "ticker": ticker,
            "free_cashflow_screen_ttm": screen_bases["screen_ttm"],
            "fcf_yield_unit_fx_error": False,
        }
    )
    stamped = stamp_primary_fcf_on_bundle(bundle, stub_row)
    return finalize_fcf_basis_bundle(stamped)


def _float_or_none(value: Any) -> float | None:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _parse_fcf_compact_value(text: str) -> float | None:
    """Parse ``_format_fcf_compact`` output such as ``£63.3M`` or ``−$66.1M``."""
    match = re.search(
        r"(?P<sign>−|-)?(?P<amount>[\d.,]+)\s*(?P<suffix>[kKmM])?",
        text.strip(),
    )
    if not match:
        return None
    amount = float(match.group("amount").replace(",", ""))
    suffix = (match.group("suffix") or "").upper()
    if suffix == "M":
        amount *= 1_000_000
    elif suffix == "K":
        amount *= 1_000
    if match.group("sign"):
        amount = -amount
    return amount


def parse_screen_ttm_from_action_note(action_note: str) -> float | None:
    """Recover Yahoo screen TTM from a persisted ``FCF basis mismatch`` note."""
    match = re.search(
        r"screen\s+ttm\s+(?P<value>[£$€−\d.,kKmM-]+)",
        str(action_note or ""),
        flags=re.IGNORECASE,
    )
    if not match:
        return None
    return _parse_fcf_compact_value(match.group("value"))


def parse_company_adjusted_from_action_note(action_note: str) -> float | None:
    """Recover company-adjusted FCF from a persisted ``FCF basis mismatch`` note."""
    match = re.search(
        r"company-adj\s+(?P<value>[£$€−\d.,kKmM-]+)",
        str(action_note or ""),
        flags=re.IGNORECASE,
    )
    if not match:
        return None
    return _parse_fcf_compact_value(match.group("value"))


def parse_filing_aligned_from_action_note(action_note: str) -> float | None:
    """Recover filing-aligned FCF from a persisted ``FCF basis mismatch`` note."""
    match = re.search(
        r"filing\s+(?P<value>[£$€−\d.,kKmM-]+)",
        str(action_note or ""),
        flags=re.IGNORECASE,
    )
    if not match:
        return None
    return _parse_fcf_compact_value(match.group("value"))


def fcf_bundle_from_persisted_report(
    fcf: dict[str, Any] | None,
    *,
    action_note: str | None = None,
    key_metrics: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Rebuild FCF basis fields for export enforcement on stale persisted reports."""
    _align_so_what_fcf_action_note_markers()
    bundle = dict(fcf) if isinstance(fcf, dict) else {}
    note = str(action_note or "")
    metrics = key_metrics or {}

    # Prefer an explicit note "filing …" figure over key_metrics FCF: metrics often
    # hold company-adjusted / policy values that are not filing-aligned OCF−CapEx.
    note_filing = parse_filing_aligned_from_action_note(note)
    filing = _float_or_none(bundle.get("filing_aligned"))
    if filing is None:
        if note_filing is not None:
            filing = note_filing
        else:
            filing = _float_or_none(metrics.get("free_cashflow")) or _float_or_none(
                metrics.get("FCF")
            )
    if filing is not None:
        bundle["filing_aligned"] = filing

    note_screen = parse_screen_ttm_from_action_note(note)
    screen = _float_or_none(bundle.get("screen_ttm"))
    if screen is None:
        screen = _float_or_none(metrics.get("free_cashflow_screen_ttm"))
    if note_screen is not None:
        filing_for_pick = filing if filing is not None else note_filing
        if screen is None or (
            filing_for_pick is not None
            and fcf_filing_screen_mismatch(
                filing_aligned=filing_for_pick,
                screen_ttm=note_screen,
            )
            and not fcf_filing_screen_mismatch(
                filing_aligned=filing_for_pick,
                screen_ttm=screen,
            )
        ):
            screen = note_screen
    elif screen is None:
        screen = note_screen
    if screen is not None:
        bundle["screen_ttm"] = screen

    company = _float_or_none(bundle.get("company_adjusted"))
    if company is None:
        company = parse_company_adjusted_from_action_note(note)
    if company is not None:
        bundle["company_adjusted"] = company

    return bundle


def screen_ttm_from_row(row: pd.Series) -> float | None:
    """Yahoo trailing FCF preserved before canonical enrichment."""
    note = str(row.get("action_note") or "")
    from_note = parse_screen_ttm_from_action_note(note)
    preserved = _float_or_none(row.get("free_cashflow_screen_ttm"))
    if from_note is not None and preserved is not None:
        filing_hint = parse_filing_aligned_from_action_note(note)
        filing = filing_hint or _float_or_none(row.get("free_cashflow"))
        if (
            filing is not None
            and fcf_filing_screen_mismatch(
                filing_aligned=filing,
                screen_ttm=from_note,
            )
            and not fcf_filing_screen_mismatch(
                filing_aligned=filing,
                screen_ttm=preserved,
            )
        ):
            return from_note
    if preserved is not None:
        return preserved
    if from_note is not None:
        return from_note
    for key in ("free_cashflow", "FCF"):
        resolved = _float_or_none(row.get(key))
        if resolved is not None:
            return resolved
    return None


def resolve_free_cashflow(row: pd.Series) -> float | None:
    """Canonical FCF for overlays and key metrics."""
    primary = _float_or_none(row.get("primary_fcf"))
    if primary is not None:
        return primary
    row_fcf = row.get("fcf") if isinstance(row.get("fcf"), dict) else None
    if row_fcf:
        bundled = _float_or_none(row_fcf.get("primary_fcf"))
        if bundled is not None:
            return bundled
    return _float_or_none(row.get("free_cashflow"))


def _fcf_sign(value: float) -> int:
    if value < 0:
        return -1
    if value > 0:
        return 1
    return 0


def fcf_values_diverge(
    canonical: float | None,
    screen_ttm: float | None,
    *,
    threshold: float = FCF_DIVERGENCE_THRESHOLD,
    sign_min_abs: float = FCF_SIGN_DIVERGENCE_MIN_ABS,
) -> bool:
    """True when signs differ by more than ``sign_min_abs``, or same-sign gap exceeds ``threshold``."""
    if canonical is None or screen_ttm is None:
        return False
    if canonical == screen_ttm:
        return False
    abs_gap = abs(canonical - screen_ttm)
    if _fcf_sign(canonical) != _fcf_sign(screen_ttm):
        return abs_gap > sign_min_abs
    denominator = max(abs(canonical), abs(screen_ttm))
    if denominator == 0:
        return False
    return abs_gap / denominator > threshold


def fcf_filing_precedence_when_majority_discarded_filing(
    *,
    filing_aligned: float | None,
    screen_ttm: float | None,
    auto_policy: dict[str, Any],
    threshold: float = FCF_FILING_SCREEN_DIVERGENCE_THRESHOLD,
) -> tuple[float | None, str | None]:
    """Prefer filing OCF−CapEx when majority policy discarded it but filing vs screen exceeds ratio."""
    if not auto_policy.get("resolved") or filing_aligned is None or screen_ttm is None:
        return None, None
    discarded = list(auto_policy.get("discarded") or [])
    if "filing_aligned" not in discarded:
        return None, None
    if not fcf_filing_screen_mismatch(
        filing_aligned=filing_aligned,
        screen_ttm=screen_ttm,
        threshold=threshold,
    ):
        return None, None
    return float(filing_aligned), "filing_aligned"


def fcf_filing_screen_mismatch(
    *,
    filing_aligned: float | None,
    screen_ttm: float | None,
    divergence_flagged: bool = False,
    threshold: float = FCF_FILING_SCREEN_DIVERGENCE_THRESHOLD,
    sign_min_abs: float = FCF_SIGN_DIVERGENCE_MIN_ABS,
) -> bool:
    """True when FCF Yield, Earnings Quality, and overlays should ignore Yahoo screen TTM."""
    if divergence_flagged:
        return True
    if filing_aligned is None or screen_ttm is None:
        return False
    if filing_aligned == screen_ttm:
        return False
    abs_gap = abs(filing_aligned - screen_ttm)
    if _fcf_sign(filing_aligned) != _fcf_sign(screen_ttm):
        if abs_gap > sign_min_abs:
            return True
        # Small-cap opposite signs (e.g. PINE.L positive screen vs negative filing)
        # can exceed filing/screen thresholds without hitting sign_min_abs.
        denominator = max(abs(filing_aligned), abs(screen_ttm))
        if denominator == 0:
            return False
        return abs_gap / denominator > threshold
    filing_abs = abs(filing_aligned)
    if filing_abs == 0:
        return False
    return abs_gap / filing_abs > threshold


def fcf_ttm_suppressed_screen_filing_mismatch_flagged(
    *,
    screen_ttm_unverified: bool,
    filing_aligned: float | None,
    screen_ttm: float | None,
    company_adjusted: float | None = None,
    filing_currency: str = "GBP",
    company_adjusted_currency: str | None = None,
) -> bool:
    """Flag when IR/management FCF on screen disagrees with filing/Yahoo while TTM is suppressed.

    UK half-year reporters often keep a Yahoo TTM close to filing-aligned FCF even when
    results prose cites a higher management FCF (e.g. BREE.L £133.2m vs £105.8m).
    """
    if not screen_ttm_unverified or filing_aligned is None:
        return False
    display_fcf = company_adjusted if company_adjusted is not None else screen_ttm
    if display_fcf is None:
        return False
    if fcf_filing_screen_mismatch(
        filing_aligned=filing_aligned,
        screen_ttm=display_fcf,
    ):
        return True
    return fcf_basis_values_diverge(
        filing_aligned,
        display_fcf,
        left_currency=filing_currency,
        right_currency=company_adjusted_currency or filing_currency,
        threshold=FCF_UNIVERSE_DIVERGENCE_THRESHOLD,
    )


def _fcf_yield_unit_fx_error_from_row(row: pd.Series) -> bool:
    unit_fx_raw = row.get("fcf_yield_unit_fx_error")
    if unit_fx_raw is None or (isinstance(unit_fx_raw, float) and pd.isna(unit_fx_raw)):
        return False
    return bool(unit_fx_raw)


def filing_aligned_primary_when_screen_company_diverge(
    *,
    screen_ttm: float | None,
    company_adjusted: float | None,
    filing_aligned: float | None,
    fcf_bundle: dict[str, Any],
    filing_currency: str = "USD",
    company_adjusted_currency: str | None = None,
) -> tuple[float | None, str | None]:
    """FGP-style overlay primary: filing when screen and company-adjusted are the split pair.

    Applies when auto-policy discarded company-adjusted, filing pairs with screen TTM,
    and both diverge from company-adjusted beyond the universe threshold. Skips stale-year
    company KPI rebinding so filing-year bridge policies (e.g. £73.8m) stay primary.
    """
    if (
        company_adjusted is None
        or screen_ttm is None
        or filing_aligned is None
        or bool(fcf_bundle.get("company_adjusted_stale_year"))
    ):
        return None, None
    discarded = fcf_bundle.get("auto_policy_discarded") or []
    if "company_adjusted" not in discarded:
        return None, None
    ca_currency = company_adjusted_currency or filing_currency
    if not fcf_basis_values_diverge(
        screen_ttm,
        float(company_adjusted),
        left_currency=filing_currency,
        right_currency=ca_currency,
        threshold=FCF_UNIVERSE_DIVERGENCE_THRESHOLD,
    ):
        return None, None
    if not _fcf_sources_agree(
        float(filing_aligned),
        screen_ttm,
        threshold=FCF_MAJORITY_AGREE_THRESHOLD,
    ):
        return None, None
    if not fcf_basis_values_diverge(
        float(filing_aligned),
        float(company_adjusted),
        left_currency=filing_currency,
        right_currency=ca_currency,
        threshold=FCF_UNIVERSE_DIVERGENCE_THRESHOLD,
    ):
        return None, None
    return float(filing_aligned), "filing_aligned"


def resolve_primary_fcf_for_overlay(
    row: pd.Series,
    fcf_bundle: dict[str, Any],
) -> tuple[float | None, str | None]:
    """Pick one auditable primary FCF for overlays and dividend-family suppression.

    Precedence (first match wins):
    1. FGP-style filing-aligned primary when screen TTM and company-adjusted diverge
       while auto-policy discarded company-adjusted (three-way cases).
    2. Reviewed or auto-resolved policy FCF when basis is not lone Yahoo screen TTM.
    3. Company-adjusted / management APM FCF when it agrees with screen TTM.
    4. When filing statutory OCF−CapEx disagrees with Yahoo TTM (or unit FX error):
       reconciled canonical when source is not screen TTM, else filing-aligned, else None.
    5. Yahoo screen TTM when bases agree.
    6. Row ``free_cashflow`` (already canonicalised on the universe frame).
    """
    screen_ttm = screen_ttm_from_row(row)
    filing_aligned_raw = fcf_bundle.get("filing_aligned")
    filing_aligned = (
        float(filing_aligned_raw) if isinstance(filing_aligned_raw, (int, float)) else None
    )
    filing_currency = str(fcf_bundle.get("currency") or "USD")
    company_adjusted_raw = fcf_bundle.get("company_adjusted")
    company_adjusted = (
        float(company_adjusted_raw) if isinstance(company_adjusted_raw, (int, float)) else None
    )
    company_adjusted_currency = fcf_bundle.get("company_adjusted_currency")

    filing_primary, filing_basis = filing_aligned_primary_when_screen_company_diverge(
        screen_ttm=screen_ttm,
        company_adjusted=company_adjusted,
        filing_aligned=filing_aligned,
        fcf_bundle=fcf_bundle,
        filing_currency=filing_currency,
        company_adjusted_currency=company_adjusted_currency,
    )
    if filing_primary is not None and filing_basis is not None:
        return filing_primary, filing_basis

    policy_fcf = fcf_bundle.get("policy_fcf")
    policy_basis = str(fcf_bundle.get("policy_basis") or "")
    if (
        fcf_bundle.get("bridge_resolved")
        and isinstance(policy_fcf, (int, float))
        and policy_basis != "screen_ttm"
    ):
        return float(policy_fcf), policy_basis or "policy_fcf"

    discarded_bases = list(fcf_bundle.get("auto_policy_discarded") or [])
    filing_precedence, filing_precedence_basis = (
        fcf_filing_precedence_when_majority_discarded_filing(
            filing_aligned=filing_aligned,
            screen_ttm=screen_ttm,
            auto_policy={
                "resolved": bool(fcf_bundle.get("auto_policy_resolved")) or bool(discarded_bases),
                "discarded": discarded_bases,
            },
        )
    )
    if filing_precedence is not None and filing_precedence_basis:
        return filing_precedence, filing_precedence_basis

    if company_adjusted is not None:
        if screen_ttm is None or not fcf_basis_values_diverge(
            screen_ttm,
            company_adjusted,
            left_currency=filing_currency,
            right_currency=company_adjusted_currency or filing_currency,
            threshold=FCF_UNIVERSE_DIVERGENCE_THRESHOLD,
        ):
            if (
                fcf_filing_screen_mismatch(
                    filing_aligned=filing_aligned,
                    screen_ttm=screen_ttm,
                    divergence_flagged=bool(fcf_bundle.get("divergence_flagged")),
                )
                and filing_aligned is not None
            ):
                return filing_aligned, "filing_aligned"
            return company_adjusted, "company_adjusted"

    mismatched = (
        bool(fcf_bundle.get("filing_screen_mismatch"))
        or fcf_filing_screen_mismatch(
            filing_aligned=filing_aligned,
            screen_ttm=screen_ttm,
            divergence_flagged=bool(fcf_bundle.get("divergence_flagged")),
        )
        or _fcf_yield_unit_fx_error_from_row(row)
    )
    if mismatched:
        canonical = fcf_bundle.get("canonical")
        source = str(fcf_bundle.get("source") or "")
        if canonical is not None and source != "screen_ttm" and not source.endswith("_screen_ttm"):
            basis = str(fcf_bundle.get("policy_basis") or "canonical")
            return float(canonical), basis
        if filing_aligned is not None:
            return filing_aligned, "filing_aligned"
        return None, None

    if screen_ttm is not None:
        return screen_ttm, "screen_ttm"

    row_fcf = _float_or_none(row.get("primary_fcf"))
    if row_fcf is not None:
        basis = row.get("primary_fcf_basis")
        return row_fcf, str(basis) if basis else "primary_fcf"
    row_fcf = _float_or_none(row.get("free_cashflow"))
    if row_fcf is not None:
        return row_fcf, "free_cashflow"
    return None, None


def stamp_primary_fcf_on_bundle(
    fcf_bundle: dict[str, Any],
    row: pd.Series,
) -> dict[str, Any]:
    """Attach ``primary_fcf`` and ``primary_fcf_basis`` to a reconciled FCF bundle."""
    primary, basis = resolve_primary_fcf_for_overlay(row, fcf_bundle)
    out = dict(fcf_bundle)
    if primary is not None:
        out["primary_fcf"] = primary
    if basis is not None:
        out["primary_fcf_basis"] = basis
    return out


def surface_primary_fcf_on_overlay_record(
    record: dict[str, Any],
    *,
    row: pd.Series | None = None,
    fcf_bundle: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Copy harmonised primary FCF fields onto a screening snapshot or signal row."""
    updated = dict(record)
    bundle = dict(fcf_bundle) if fcf_bundle else {}
    if not bundle and isinstance(updated.get("fcf"), dict):
        bundle = dict(updated["fcf"])
    series = row if row is not None else pd.Series(updated)
    bundle = stamp_primary_fcf_on_bundle(bundle, series)
    primary = bundle.get("primary_fcf")
    basis = bundle.get("primary_fcf_basis")
    if primary is not None:
        updated["primary_fcf"] = primary
        updated["free_cashflow"] = primary
    if basis is not None:
        updated["primary_fcf_basis"] = basis
    if bundle:
        updated["fcf"] = bundle
    return updated


def overlay_free_cashflow_from_bundle(
    row: pd.Series,
    fcf_bundle: dict[str, Any],
) -> float | None:
    """Pick company-adjusted or filing-aligned FCF; never Yahoo TTM when bases diverge."""
    primary, _ = resolve_primary_fcf_for_overlay(row, fcf_bundle)
    return primary


def fcf_bundle_for_sector_overlay_registry(
    snapshot: dict[str, Any],
    fcf_bundle: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Merge export-time bundle with persisted snapshot ``fcf`` for overlay harmonisation."""
    merged: dict[str, Any] = dict(fcf_bundle) if fcf_bundle else {}
    snapshot_fcf = snapshot.get("fcf")
    if isinstance(snapshot_fcf, dict):
        for key, value in snapshot_fcf.items():
            if value is None or (isinstance(value, float) and pd.isna(value)):
                continue
            merged[key] = value
    return merged


def harmonize_snapshot_fcf_for_sector_overlay_registry(
    snapshot: dict[str, Any],
    *,
    fcf_bundle: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Align primary FCF fields before sector/cyclical overlay registry evaluation."""
    prior_series = pd.Series(snapshot)
    preserved_screen_ttm = _float_or_none(prior_series.get("free_cashflow_screen_ttm"))
    if preserved_screen_ttm is None:
        preserved_screen_ttm = screen_ttm_from_row(prior_series)

    resolved_bundle = fcf_bundle_for_sector_overlay_registry(snapshot, fcf_bundle) or None
    updated = surface_primary_fcf_on_overlay_record(
        snapshot,
        row=prior_series,
        fcf_bundle=resolved_bundle,
    )
    bundle = updated.get("fcf") if isinstance(updated.get("fcf"), dict) else {}
    screen_ttm = _float_or_none(bundle.get("screen_ttm"))
    if screen_ttm is None:
        screen_ttm = preserved_screen_ttm
    if screen_ttm is not None:
        updated["free_cashflow_screen_ttm"] = screen_ttm
    return updated


def _piotroski_f_score_int(value: Any) -> int | None:
    """Coerce snapshot or model Piotroski payload to an integer F-score."""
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
    from value_investor.scoring.healthcare_overlay import (
        apply_healthcare_export_enforcement,
        piotroski_score_for_ticker,
        trailing_free_cashflow_for_healthcare_overlay,
    )

    updated = dict(snapshot)
    if harmonize_fcf:
        updated = harmonize_snapshot_fcf_for_sector_overlay_registry(
            updated,
            fcf_bundle=fcf_bundle,
        )

    screen_signal = str(updated.get("signal") or "hold")
    adjusted_signal = str(updated.get("adjusted_signal") or screen_signal)

    piotroski_f_score = _piotroski_f_score_int(updated.get("piotroski_f_score"))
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


def enforce_sector_cyclical_overlay_registry_in_snapshot(
    snapshot: dict[str, Any],
    *,
    model_results: pd.DataFrame | None = None,
    fcf_bundle: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Rebuild sector/cyclical hook registry from harmonized FCF and overlay flags."""
    from value_investor.scoring.healthcare_overlay import piotroski_score_for_ticker
    from value_investor.scoring.sector_cyclical_overlay_registry import (
        build_sector_cyclical_overlay_registry,
        sector_cyclical_overlay_hooks_csv,
    )

    updated = harmonize_snapshot_fcf_for_sector_overlay_registry(snapshot, fcf_bundle=fcf_bundle)
    updated = enforce_healthcare_negative_fcf_overlay_in_snapshot(
        updated,
        model_results=model_results,
        harmonize_fcf=False,
    )
    piotroski: int | None = _piotroski_f_score_int(updated.get("piotroski_f_score"))
    if piotroski is None and model_results is not None and not model_results.empty:
        ticker = str(updated.get("ticker") or "")
        if ticker:
            piotroski = piotroski_score_for_ticker(model_results[model_results["ticker"] == ticker])

    registry = build_sector_cyclical_overlay_registry(
        pd.Series(updated),
        piotroski_f_score=piotroski,
    )
    updated["sector_cyclical_overlay_registry"] = registry
    updated["sector_cyclical_overlay_hooks"] = sector_cyclical_overlay_hooks_csv(
        registry.get("active_hook_ids") or []
    )
    return updated


def _format_fcf_compact(value: float, *, currency: str = "USD") -> str:
    sign = "−" if value < 0 else ""
    abs_val = abs(value)
    symbol = {"GBP": "£", "EUR": "€"}.get(currency.upper(), "$")
    if abs_val >= 1_000_000:
        scaled = abs_val / 1_000_000
        if scaled == int(scaled):
            return f"{sign}{symbol}{int(scaled)}M"
        return f"{sign}{symbol}{scaled:.1f}M"
    if abs_val >= 1_000:
        scaled = abs_val / 1_000
        if scaled == int(scaled):
            return f"{sign}{symbol}{int(scaled)}K"
        return f"{sign}{symbol}{scaled:.1f}K"
    if abs_val == int(abs_val):
        return f"{sign}{symbol}{int(abs_val)}"
    return f"{sign}{symbol}{abs_val:.1f}"


def format_fcf_basis_action_note(
    *,
    filing_aligned: float | None,
    screen_ttm: float | None,
    company_adjusted: float | None = None,
    filing_currency: str = "USD",
    company_adjusted_currency: str | None = None,
    screen_ttm_unverified: bool = False,
    policy_basis: str | None = None,
    filing_aligned_primary: bool = False,
) -> str:
    """Surface filing-aligned, screen TTM, and company-adjusted FCF side-by-side."""
    parts: list[str] = []
    if filing_aligned is not None:
        filing_label = "filing (primary)" if filing_aligned_primary else "filing"
        parts.append(
            f"{filing_label} {_format_fcf_compact(filing_aligned, currency=filing_currency)}"
        )
    include_screen_ttm = screen_ttm is not None
    # MGNS-style: when filing is policy and IR/management FCF is on the note, drop
    # unverified Yahoo screen TTM; keep screen when only filing vs screen are shown
    # (WIX/BT-style mismatch notes still need the screen column).
    if (
        include_screen_ttm
        and screen_ttm_unverified
        and filing_aligned is not None
        and policy_basis == "filing_aligned"
        and company_adjusted is not None
    ):
        include_screen_ttm = False
    if include_screen_ttm:
        screen_label = "screen TTM (unverified)" if screen_ttm_unverified else "screen TTM"
        parts.append(f"{screen_label} {_format_fcf_compact(screen_ttm, currency=filing_currency)}")
    if company_adjusted is not None:
        parts.append(
            "company-adj "
            f"{_format_fcf_compact(company_adjusted, currency=company_adjusted_currency or 'GBP')}"
        )
    return "FCF basis mismatch: " + " | ".join(parts)


_FCF_DEFINITION_DIVERGENCE_COVERAGE_RES = re.compile(
    r"FCF definition divergence:\s*statutory\s+([\d.]+)\s*[×x]\s+vs\s+management\s+([\d.]+)\s*[×x]",
    re.IGNORECASE,
)


def parse_fcf_definition_divergence_coverage_from_action_note(
    action_note: str | None,
) -> tuple[bool, float | None, float | None]:
    """Recover statutory vs management dividend cover from a persisted FCF divergence note."""
    if not action_note:
        return False, None, None
    match = _FCF_DEFINITION_DIVERGENCE_COVERAGE_RES.search(action_note)
    if not match:
        return False, None, None
    return True, float(match.group(1)), float(match.group(2))


def format_fcf_definition_divergence_action_note(
    *,
    fcf_dividend_coverage_net: float | None,
    fcf_dividend_coverage_gross: float | None,
) -> str:
    """Surface labelled statutory vs management dividend coverage when OCF definitions diverge."""
    parts: list[str] = []
    if fcf_dividend_coverage_net is not None:
        parts.append(f"statutory {fcf_dividend_coverage_net:.2f}×")
    if fcf_dividend_coverage_gross is not None:
        parts.append(f"management {fcf_dividend_coverage_gross:.2f}×")
    if not parts:
        return "FCF definition divergence"
    return "FCF definition divergence: " + " vs ".join(parts) + " dividend coverage"


def fcf_action_note_mismatch(
    *,
    filing_aligned: float | None,
    screen_ttm: float | None,
    company_adjusted: float | None = None,
    filing_currency: str = "USD",
    company_adjusted_currency: str | None = None,
    divergence_flagged: bool = False,
    fcf_definition_divergence: bool = False,
) -> bool:
    """True when run-history action notes should surface FCF basis or definition divergence."""
    if fcf_definition_divergence:
        return True
    if fcf_universe_divergence_flagged(
        filing_aligned=filing_aligned,
        screen_ttm=screen_ttm,
        company_adjusted=company_adjusted,
        filing_currency=filing_currency,
        company_adjusted_currency=company_adjusted_currency,
    ):
        return True
    return fcf_filing_screen_mismatch(
        filing_aligned=filing_aligned,
        screen_ttm=screen_ttm,
        divergence_flagged=divergence_flagged,
    )


def format_fcf_divergence_action_note(
    canonical: float,
    screen_ttm: float,
    *,
    filing_currency: str = "USD",
) -> str:
    """Surface both FCF figures when filing-aligned and screen TTM disagree."""
    return (
        f"FCF filing-aligned {_format_fcf_compact(canonical, currency=filing_currency)} "
        f"vs screen TTM {_format_fcf_compact(screen_ttm, currency=filing_currency)}"
    )


def append_fcf_divergence_to_action_note(
    action_note: str,
    *,
    canonical: float | None,
    screen_ttm: float | None,
    fcf_bundle: dict[str, Any] | None = None,
    fcf_dividend_coverage_net: float | None = None,
    fcf_dividend_coverage_gross: float | None = None,
    fcf_definition_divergence: bool = False,
) -> str:
    """Append a compact FCF bridge note when FCF bases diverge beyond thresholds."""
    bundle = fcf_bundle or {}
    filing_aligned = bundle.get("filing_aligned", canonical)
    company_adjusted = bundle.get("company_adjusted")
    company_adjusted_currency = bundle.get("company_adjusted_currency")
    filing_currency = str(bundle.get("currency") or "USD")
    divergence_flagged = bool(bundle.get("divergence_flagged"))
    filing_for_mismatch = filing_aligned if filing_aligned is not None else canonical
    definition_divergence = fcf_definition_divergence or bool(
        bundle.get("fcf_definition_divergence")
    )
    coverage_net = fcf_dividend_coverage_net
    if coverage_net is None:
        coverage_net = bundle.get("fcf_dividend_coverage_net")
    coverage_gross = fcf_dividend_coverage_gross
    if coverage_gross is None:
        coverage_gross = bundle.get("fcf_dividend_coverage_gross")

    filing_aligned_for_note = (
        _float_or_none(filing_aligned) if filing_aligned is not None else _float_or_none(canonical)
    )
    company_adjusted_float = _float_or_none(company_adjusted)
    filing_primary, filing_primary_basis = filing_aligned_primary_when_screen_company_diverge(
        screen_ttm=screen_ttm,
        company_adjusted=company_adjusted_float,
        filing_aligned=filing_aligned_for_note,
        fcf_bundle=bundle,
        filing_currency=filing_currency,
        company_adjusted_currency=company_adjusted_currency,
    )
    filing_aligned_primary = (
        filing_primary_basis == "filing_aligned"
        and filing_primary is not None
        and fcf_three_way_mismatch_flagged(
            filing_aligned=filing_aligned_for_note,
            screen_ttm=screen_ttm,
            company_adjusted=company_adjusted_float,
            filing_currency=filing_currency,
            company_adjusted_currency=company_adjusted_currency,
        )
    )

    notes: list[str] = []
    if fcf_action_note_mismatch(
        filing_aligned=filing_for_mismatch,
        screen_ttm=screen_ttm,
        company_adjusted=company_adjusted,
        filing_currency=filing_currency,
        company_adjusted_currency=company_adjusted_currency,
        divergence_flagged=divergence_flagged,
        fcf_definition_divergence=definition_divergence,
    ):
        if (
            company_adjusted is not None
            or divergence_flagged
            or fcf_universe_divergence_flagged(
                filing_aligned=filing_for_mismatch,
                screen_ttm=screen_ttm,
                company_adjusted=company_adjusted,
                filing_currency=filing_currency,
                company_adjusted_currency=company_adjusted_currency,
            )
        ):
            notes.append(
                format_fcf_basis_action_note(
                    filing_aligned=filing_aligned if filing_aligned is not None else canonical,
                    screen_ttm=screen_ttm,
                    company_adjusted=company_adjusted,
                    filing_currency=filing_currency,
                    company_adjusted_currency=company_adjusted_currency,
                    screen_ttm_unverified=bool(bundle.get("screen_ttm_unverified")),
                    policy_basis=str(bundle.get("policy_basis") or "") or None,
                    filing_aligned_primary=filing_aligned_primary,
                )
            )
        elif canonical is not None and screen_ttm is not None:
            notes.append(
                format_fcf_divergence_action_note(
                    canonical,
                    screen_ttm,
                    filing_currency=filing_currency,
                )
            )

    if definition_divergence:
        notes.append(
            format_fcf_definition_divergence_action_note(
                fcf_dividend_coverage_net=_float_or_none(coverage_net),
                fcf_dividend_coverage_gross=_float_or_none(coverage_gross),
            )
        )

    if not notes:
        return action_note

    divergence_note = " | ".join(notes)
    if action_note and divergence_note in action_note:
        return action_note
    if action_note:
        return f"{action_note} | {divergence_note}"
    return divergence_note


def enrich_universe_with_canonical_fcf(
    universe: pd.DataFrame,
    output_dir: Path | None = None,
) -> pd.DataFrame:
    """Replace ``free_cashflow`` with filing/policy canonical values when research caches exist.

    When filing and screen TTM diverge, never keep Yahoo TTM as ``free_cashflow``.
    """
    if universe.empty or "free_cashflow" not in universe.columns:
        return universe

    out = universe.copy()
    if "fcf_yield_unit_fx_error" not in out.columns:
        out["fcf_yield_unit_fx_error"] = False
    screen_ttms: list[float | None] = []
    primaries: list[float | None] = []
    primary_bases: list[str | None] = []
    mismatched_flags: list[bool] = []

    for index, row in out.iterrows():
        screen_ttm = screen_ttm_from_row(row)
        bundle = reconcile_fcf_for_ticker(
            str(row["ticker"]),
            screen_ttm=screen_ttm,
            output_dir=output_dir,
        )
        screen_ttms.append(screen_ttm)
        filing_currency = str(bundle.get("currency") or "GBP")
        unit_fx_error = fcf_yield_unit_fx_error_detected(
            screen_ttm=screen_ttm,
            market_cap=_float_or_none(row.get("market_cap")),
            filing_aligned=_float_or_none(bundle.get("filing_aligned")),
            company_adjusted=_float_or_none(bundle.get("company_adjusted")),
            canonical=_float_or_none(bundle.get("canonical")),
            filing_currency=filing_currency,
            company_adjusted_currency=bundle.get("company_adjusted_currency"),
        )
        out.at[index, "fcf_yield_unit_fx_error"] = unit_fx_error
        mismatched = bool(bundle.get("filing_screen_mismatch")) or fcf_filing_screen_mismatch(
            filing_aligned=bundle.get("filing_aligned"),
            screen_ttm=screen_ttm,
            divergence_flagged=bool(bundle.get("divergence_flagged")),
        )
        mismatched_flags.append(mismatched or unit_fx_error)
        overlay_row = row.copy()
        overlay_row["fcf_yield_unit_fx_error"] = unit_fx_error
        primary, basis = resolve_primary_fcf_for_overlay(overlay_row, bundle)
        primaries.append(primary)
        primary_bases.append(basis)

    out["free_cashflow_screen_ttm"] = screen_ttms
    out["primary_fcf"] = primaries
    out["primary_fcf_basis"] = primary_bases
    out["free_cashflow"] = [
        primary if primary is not None else (None if mismatched else screen)
        for primary, screen, mismatched in zip(
            primaries, screen_ttms, mismatched_flags, strict=True
        )
    ]
    return out


def enrich_universe_with_filing_metrics(
    universe: pd.DataFrame,
    output_dir: Path | None = None,
) -> pd.DataFrame:
    """Fill missing cash-flow and adjusted-earnings fields from cached ``financials_annual.json``."""
    if universe.empty:
        return universe

    out = universe.copy()
    for key in _FILING_METRIC_KEYS:
        if key not in out.columns:
            out[key] = None
    if "earnings_growth_screen_ttm" not in out.columns:
        out["earnings_growth_screen_ttm"] = None

    for index, row in out.iterrows():
        ticker = str(row["ticker"])
        screen_growth = _float_or_none(row.get("earnings_growth"))
        if screen_growth is not None:
            current_screen = out.at[index, "earnings_growth_screen_ttm"]
            if current_screen is None or (
                isinstance(current_screen, float) and pd.isna(current_screen)
            ):
                out.at[index, "earnings_growth_screen_ttm"] = screen_growth

        financials = load_cached_financials(ticker, output_dir=output_dir)
        if not financials:
            continue

        extracted = extract_filing_metrics_from_annual_financials(financials)
        gross_ocf = extract_gross_cash_from_operations_for_ticker(ticker, output_dir=output_dir)
        if gross_ocf is not None:
            extracted["operating_cashflow_gross"] = gross_ocf
            out.at[index, "operating_cashflow_gross"] = gross_ocf

        for key, value in extracted.items():
            if value is None:
                continue
            current = out.at[index, key]
            if current is None or (isinstance(current, float) and pd.isna(current)):
                out.at[index, key] = value

        coverage = compute_dual_fcf_dividend_coverage(
            operating_cashflow=_float_or_none(out.at[index, "operating_cashflow"]),
            operating_cashflow_gross=_float_or_none(out.at[index, "operating_cashflow_gross"]),
            capital_expenditure=_float_or_none(out.at[index, "capital_expenditure"]),
            dividends_paid=_float_or_none(out.at[index, "dividends_paid"]),
            free_cashflow=_float_or_none(out.at[index, "free_cashflow"]),
        )
        for key, value in coverage.items():
            if value is not None:
                out.at[index, key] = value

        statutory_ocf = _float_or_none(out.at[index, "operating_cashflow"])
        gross_ocf = _float_or_none(out.at[index, "operating_cashflow_gross"])
        screen_ttm = screen_ttm_from_row(out.loc[index])
        fcf_bundle = reconcile_fcf_for_ticker(
            ticker,
            screen_ttm=screen_ttm,
            output_dir=output_dir,
        )
        filing_currency = str(fcf_bundle.get("currency") or "GBP")
        definition_divergence = bool(fcf_bundle.get("fcf_definition_divergence"))
        if not definition_divergence:
            definition_divergence = fcf_basis_definition_divergence(
                operating_cashflow=statutory_ocf,
                operating_cashflow_gross=gross_ocf,
                filing_aligned=_float_or_none(fcf_bundle.get("filing_aligned")),
                screen_ttm=screen_ttm,
                company_adjusted=_float_or_none(fcf_bundle.get("company_adjusted")),
                filing_currency=filing_currency,
                company_adjusted_currency=fcf_bundle.get("company_adjusted_currency"),
            )
        if bool(fcf_bundle.get("fcf_definition_divergence")) or bool(
            fcf_bundle.get("ttm_suppressed_screen_filing_mismatch")
        ):
            definition_divergence = True
        divergence_flagged = bool(fcf_bundle.get("fcf_divergence_flagged")) or bool(
            fcf_bundle.get("ttm_suppressed_screen_filing_mismatch")
        )
        out.at[index, "fcf_definition_divergence"] = definition_divergence
        out.at[index, "fcf_divergence_flagged"] = divergence_flagged

        interim_decline = extract_interim_eps_decline_for_ticker(ticker, output_dir=output_dir)
        if interim_decline is not None:
            current = out.at[index, "interim_eps_decline_pct"]
            if current is None or (isinstance(current, float) and pd.isna(current)):
                out.at[index, "interim_eps_decline_pct"] = interim_decline

        interim_dividend_cut = extract_interim_dividend_cut_for_ticker(
            ticker,
            output_dir=output_dir,
        )
        if interim_dividend_cut is not None:
            current = out.at[index, "interim_dividend_cut_pct"]
            if current is None or (isinstance(current, float) and pd.isna(current)):
                out.at[index, "interim_dividend_cut_pct"] = interim_dividend_cut

        screen_adjusted_baseline = resolve_screen_adjusted_eps_growth_baseline(out.loc[index])
        if screen_adjusted_baseline is not None:
            out.at[index, "adjusted_eps_growth_screen_pct"] = screen_adjusted_baseline

        adjusted_growth = extract_adjusted_eps_growth_for_ticker(
            ticker,
            output_dir=output_dir,
            financials=financials,
        )
        if adjusted_growth is not None:
            out.at[index, "filing_latest_adjusted_eps_growth_pct"] = adjusted_growth
            if adjusted_eps_filing_screen_divergence(screen_adjusted_baseline, adjusted_growth):
                out.at[index, "adjusted_eps_filing_screen_divergence_warning"] = True
            out.at[index, "adjusted_eps_growth_pct"] = adjusted_growth

        yahoo_normalized_growth = extract_yahoo_normalized_income_growth_for_ticker(
            ticker,
            output_dir=output_dir,
            financials=financials,
        )
        if yahoo_normalized_growth is not None:
            current = out.at[index, "yahoo_normalized_income_growth_pct"]
            if current is None or (isinstance(current, float) and pd.isna(current)):
                out.at[index, "yahoo_normalized_income_growth_pct"] = yahoo_normalized_growth

        filing_growth = resolve_model_earnings_growth(out.loc[index])
        if filing_growth is not None:
            out.at[index, "earnings_growth"] = filing_growth
            source = resolve_model_earnings_growth_source(out.loc[index])
            if source is not None:
                out.at[index, "earnings_growth_pct_source"] = source

    return out


def _align_so_what_fcf_action_note_markers() -> None:
    """Align so-what FCF note flags with export enforcement (batched ticker scans)."""
    import sys

    mod = sys.modules.get("value_investor.so_what_closure")
    if mod is None or getattr(mod, "_fcf_enforcement_markers_aligned", False):
        return

    from value_investor.scoring.fcf_basis_overlay import action_note_has_fcf_basis_concern

    def _has_action_note_marker(report: dict[str, Any]) -> bool:
        raw_fcf = report.get("fcf") if isinstance(report.get("fcf"), dict) else None
        key_metrics = (
            report.get("key_metrics") if isinstance(report.get("key_metrics"), dict) else None
        )
        return action_note_has_fcf_basis_concern(
            action_note=str(report.get("action_note") or ""),
            fcf_bundle=raw_fcf,
            key_metrics=key_metrics,
        )

    mod._has_action_note_marker = _has_action_note_marker  # type: ignore[attr-defined]
    mod._fcf_enforcement_markers_aligned = True  # type: ignore[attr-defined]


_align_so_what_fcf_action_note_markers()

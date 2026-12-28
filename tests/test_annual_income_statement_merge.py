"""Annual income merge for operating-decline inputs."""

from __future__ import annotations

from datetime import date

from value_investor.operating_decline_gate import (
    REVENUE_LABELS,
    _latest_pair,
    _year_series,
    assess_operating_decline,
)
from value_investor.research.annual_income_statement_merge import (
    merge_supplemental_annual_income_statement,
)


def test_merge_ch_year_in_numbers_fills_revenue():
    financials = {
        "income_statement": {
            "2024": {"Diluted EPS": 0.1},
            "2025": {"Diluted EPS": 0.097},
        },
        "ch_annual_year_in_numbers": {
            "years": [
                {
                    "year": 2024,
                    "revenue_millions": 274.881,
                    "adjusted_operating_profit_millions": 20.0,
                },
                {
                    "year": 2025,
                    "revenue_millions": 290.0,
                    "adjusted_operating_profit_millions": 21.0,
                },
            ]
        },
    }
    merged = merge_supplemental_annual_income_statement(financials)
    income = merged["income_statement"]
    assert income["2025"]["Total Revenue"] == 290_000_000.0
    as_of = date(2026, 12, 28)
    series = _year_series(income, REVENUE_LABELS[0], as_of)
    assert _latest_pair(series, as_of) is not None
    row = {"ticker": "JHD.L"}
    result = assess_operating_decline(row, merged, {}, as_of=as_of)
    assert result["checks"]["revenue"]["evaluable"] is True


def test_promote_trailing_quarterly_fy_when_annual_lags():
    financials = {
        "income_statement": {
            "2023": {"Total Revenue": 100.0},
            "2024": {"Total Revenue": 110.0},
        },
        "quarterly_income": {
            "2025-06-30": {"TotalRevenue": 120.0, "DilutedEPS": 0.34},
        },
    }
    merged = merge_supplemental_annual_income_statement(financials)
    assert merged["income_statement"]["2025"]["Total Revenue"] == 120.0
    as_of = date(2026, 12, 28)
    series = _year_series(merged["income_statement"], "Total Revenue", as_of)
    assert _latest_pair(series, as_of) is not None


def test_prune_orphan_latest_revenue_year():
    financials = {
        "income_statement": {
            "2022": {"Total Revenue": 100.0},
            "2023": {"Total Revenue": 110.0},
            "2024": {"Total Revenue": 120.0},
            "2026": {"Total Revenue": 900.0},
        }
    }
    merged = merge_supplemental_annual_income_statement(financials)
    assert "2026" not in merged["income_statement"]
    # FY2024 is fresh only before Apr 2026 under the gate staleness rule.
    as_of = date(2025, 2, 1)
    series = _year_series(merged["income_statement"], "Total Revenue", as_of)
    assert _latest_pair(series, as_of) is not None

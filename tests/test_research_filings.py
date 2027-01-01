"""Tests for primary RNS/results and SEC EDGAR filings ingest (separate from Yahoo)."""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

import pandas as pd
import pytest
from live_network_transport import hunter_live_filing_body

from value_investor.fetch import CompanyMetrics
from value_investor.financials import extract_statement_metrics
from value_investor.research.filings import (
    _BUILTIN_IR_URLS,
    _IR_ALLOWLIST_URL_PERIOD,
    _PDF_DEPTH_LEAD_CHARS,
    PARKED_SOURCE_HUNTER_SKIP,
    _apply_headline_period,
    _compose_filing_body_with_depth_sections,
    _compose_pdf_body_text,
    _extract_filing_document_text,
    _extract_investegate_html_headline,
    _extract_investegate_html_text,
    _extract_ixbrl_html_text,
    _extract_pdf_depth_sections,
    _fetch_ir_allowlist_body,
    _fetch_rns_filing_body_for_refetch,
    _filing_text_is_substantive,
    _google_news_symbol_clause,
    _infer_filing_period_from_row,
    _ir_allowlist_period_from_url,
    _ir_allowlist_row_needs_body_refetch,
    _ir_body_content_hash,
    _is_investegate_ai_summary_body,
    _is_lse_rns_pdf_url,
    _is_lse_rns_url,
    _is_other_results_rns_row,
    _is_statutory_results_headline,
    _issuer_matches_sec_name,
    _match_ir_row_to_investegate,
    _normalize_rns_document_url,
    _resolve_ir_allowlist_fetch_url,
    _resolve_lse_news_article_embedded_pdf,
    _rns_row_needs_body_refetch,
    _sanitize_investegate_announcement_url,
    _scrub_misattributed_filing_rows,
    _sec_edgar_supplement_allowed,
    _sec_href_to_archive_url,
    _uk_ticker_sec_dual_listed,
    _validate_ir_allowlist_body_content,
    _validate_rns_filing_body_content,
    _validate_rns_html_headline_match,
    asx_markit_file_url,
    classify_companies_house_period,
    classify_filing_entity_type,
    classify_filing_period,
    classify_rns_headline,
    dedupe_rns_results_document_rows,
    enrich_filing_rows,
    fetch_filing_body,
    fetch_filings_asx_direct,
    fetch_filings_esef_direct,
    fetch_filings_euro_news,
    fetch_filings_google_news,
    fetch_filings_investegate_company,
    fetch_filings_ir_allowlist,
    fetch_rns_filing_body,
    filter_misattributed_filings,
    headline_relevant_to_issuer,
    ingest_filings,
    install_fetch_cashflow_fallback,
    ir_allowlist_direct_eligible,
    load_ir_url_allowlist,
    merge_filings,
    merge_ir_allowlist_filings,
    period_body_coverage,
    prune_orphaned_filing_bodies,
    reconcile_filing_body_flags,
    reconcile_filings_index_body_flags,
    refetch_companies_house_filing_bodies,
    refetch_indexed_without_body_filing_bodies,
    refetch_investegate_filing_bodies,
    refetch_ir_allowlist_filing_bodies,
    refetch_ir_presentation_sources,
    refetch_missing_filing_bodies,
    refetch_residual_filing_bodies,
    refetch_ticker_rns_api_filing_bodies,
    refetch_uk_primary_filing_bodies,
    refresh_sources_yahoo_cashflow_metrics,
    refresh_uk_filing_listings_into_index,
    resolve_filing_aligned_fcf_canonical,
    resolve_filings_regime,
    resolve_google_news_publisher_url,
    resolve_investegate_document_url,
    resolve_investegate_lse_pdf_url,
    resolve_lse_document_url,
    resolve_lse_rns_document_url,
    resolve_sec_cik,
    sanitize_filings_index,
    select_research_filing_slot_rows,
    standardise_investegate_lse_fetch_url,
    summarize_filings,
    supplement_companies_house_pdf_bodies_when_rns_thin,
    supplement_company_metrics_cashflow,
    uk_rns_bodies_empty_or_thin,
)
from value_investor.research.ingest import (
    apply_cashflow_metrics_fallback,
    enrich_screening_snapshot_with_yahoo_quarterly,
    extract_cashflow_metrics_from_annual_financials,
    extract_ttm_cashflow_metrics_from_quarterly,
    fetch_annual_financials,
    ingest_research_sources,
    quarterly_cashflow_has_usable_series,
    quarterly_income_has_usable_series,
    refresh_financials_cashflow_metrics,
    summarize_yahoo_quarterly_for_snapshot,
    sync_snapshot_fcf_screen_ttm_verification,
)


def test_extract_ttm_cashflow_metrics_from_quarterly():
    """Regression: mechanical TTM FCF from four Yahoo quarterly cash-flow columns."""
    financials = {
        "quarterly_cashflow": {
            "2025-09-30": {
                "Operating Cash Flow": 29_728_000_000.0,
                "Capital Expenditure": -3_242_000_000.0,
                "Free Cash Flow": 26_486_000_000.0,
            },
            "2025-06-30": {
                "Operating Cash Flow": 53_925_000_000.0,
                "Capital Expenditure": -2_373_000_000.0,
                "Free Cash Flow": 51_552_000_000.0,
            },
            "2025-03-31": {
                "Operating Cash Flow": 28_702_000_000.0,
                "Capital Expenditure": -1_971_000_000.0,
                "Free Cash Flow": 26_731_000_000.0,
            },
            "2024-12-31": {
                "Operating Cash Flow": 34_369_000_000.0,
                "Capital Expenditure": -2_455_000_000.0,
                "Free Cash Flow": 31_914_000_000.0,
            },
        }
    }
    metrics = extract_ttm_cashflow_metrics_from_quarterly(financials)
    assert metrics["operating_cashflow_ttm"] == pytest.approx(146_724_000_000.0)
    assert metrics["capital_expenditure_ttm"] == pytest.approx(-10_041_000_000.0)
    assert metrics["free_cashflow_ttm"] == pytest.approx(136_683_000_000.0)


def test_extract_cashflow_metrics_merges_annual_and_ttm():
    financials = {
        "cash_flow": {
            "2025": {"Operating Cash Flow": 436_000_000.0, "Free Cash Flow": 119_000_000.0},
        },
        "quarterly_cashflow": {
            "2025-06-30": {
                "Operating Cash Flow": 214_000_000.0,
                "Capital Expenditure": -122_000_000.0,
                "Free Cash Flow": 92_000_000.0,
            },
            "2024-12-31": {
                "Operating Cash Flow": 150_000_000.0,
                "Capital Expenditure": -80_000_000.0,
                "Free Cash Flow": 70_000_000.0,
            },
            "2024-09-30": {
                "Operating Cash Flow": 120_000_000.0,
                "Capital Expenditure": -60_000_000.0,
                "Free Cash Flow": 60_000_000.0,
            },
            "2024-06-30": {
                "Operating Cash Flow": 110_000_000.0,
                "Capital Expenditure": -55_000_000.0,
                "Free Cash Flow": 55_000_000.0,
            },
        },
    }
    metrics = extract_cashflow_metrics_from_annual_financials(financials)
    assert metrics["operating_cashflow"] == 436_000_000.0
    assert metrics["free_cashflow"] == 119_000_000.0
    assert metrics["operating_cashflow_ttm"] == pytest.approx(594_000_000.0)
    assert metrics["free_cashflow_ttm"] == pytest.approx(277_000_000.0)


def test_apply_ttm_cashflow_gate_suppresses_when_quarterly_empty():
    """Regression: HIK.L-style empty quarterly_cashflow must not emit mechanical TTM FCF."""
    financials = {
        "cash_flow": {
            "2025": {
                "Operating Cash Flow": 436_000_000.0,
                "Capital Expenditure": -317_000_000.0,
                "Free Cash Flow": 119_000_000.0,
            },
        },
        "quarterly_cashflow": {},
    }
    metrics = extract_cashflow_metrics_from_annual_financials(financials)
    assert metrics["free_cashflow"] == 119_000_000.0
    assert "free_cashflow_ttm" not in metrics
    assert metrics["ttm_cashflow_suppressed"] is True
    assert metrics["ttm_cashflow_suppressed_reason"] == "quarterly_cashflow_empty"


def test_quarterly_cashflow_has_usable_series_requires_cashflow_lines():
    assert not quarterly_cashflow_has_usable_series({})
    assert not quarterly_cashflow_has_usable_series({"2025-06-30": {"Repayment Of Debt": -1.0}})
    assert quarterly_cashflow_has_usable_series(
        {"2025-06-30": {"Operating Cash Flow": 214_000_000.0}}
    )


def test_fetch_annual_financials_resolves_quarterly_cashflow_from_alternate_attr(monkeypatch):
    cashflow_df = pd.DataFrame(
        {"2024": [90_800_000.0, 55_000_000.0]},
        index=["Operating Cash Flow", "Free Cash Flow"],
    )
    quarterly_cashflow_df = pd.DataFrame(
        {
            pd.Timestamp("2025-06-30"): [214_000_000.0, -122_000_000.0, 92_000_000.0],
            pd.Timestamp("2024-12-31"): [150_000_000.0, -80_000_000.0, 70_000_000.0],
            pd.Timestamp("2024-09-30"): [120_000_000.0, -60_000_000.0, 60_000_000.0],
            pd.Timestamp("2024-06-30"): [110_000_000.0, -55_000_000.0, 55_000_000.0],
        },
        index=["Operating Cash Flow", "Capital Expenditure", "Free Cash Flow"],
    )

    class DummyTicker:
        financials = pd.DataFrame()
        balance_sheet = pd.DataFrame()
        cashflow = cashflow_df
        quarterly_financials = None
        quarterly_cashflow = pd.DataFrame()
        quarterly_cash_flow = quarterly_cashflow_df

    monkeypatch.setattr("value_investor.research.ingest.yf.Ticker", lambda _t: DummyTicker())
    payload = fetch_annual_financials("HIK.L")
    assert payload["quarterly_cashflow_source"] == "quarterly_cash_flow"
    assert payload["quarterly_cashflow"]["2025-06-30"]["Operating Cash Flow"] == 214_000_000.0
    assert payload["cashflow_metrics"]["free_cashflow_ttm"] == pytest.approx(277_000_000.0)
    assert "ttm_cashflow_suppressed" not in payload["cashflow_metrics"]


def test_fetch_annual_financials_uk_empty_quarterly_suppresses_ttm(monkeypatch):
    """Regression: UK (.L) tickers with empty Yahoo quarterly cashflow gate TTM at fetch."""
    cashflow_df = pd.DataFrame(
        {"2025": [436_000_000.0, -317_000_000.0, 119_000_000.0]},
        index=["Operating Cash Flow", "Capital Expenditure", "Free Cash Flow"],
    )

    class DummyTicker:
        financials = pd.DataFrame()
        balance_sheet = pd.DataFrame()
        cashflow = cashflow_df
        quarterly_financials = None
        quarterly_cashflow = pd.DataFrame()
        quarterly_cash_flow = pd.DataFrame()

    monkeypatch.setattr("value_investor.research.ingest.yf.Ticker", lambda _t: DummyTicker())
    for ticker in ("HIK.L", "ITV.L"):
        payload = fetch_annual_financials(ticker)
        assert payload["ticker"] == ticker
        assert payload["quarterly_cashflow"] == {}
        assert payload["cashflow_metrics"]["free_cashflow"] == 119_000_000.0
        assert "free_cashflow_ttm" not in payload["cashflow_metrics"]
        assert payload["cashflow_metrics"]["ttm_cashflow_suppressed"] is True
        assert (
            payload["cashflow_metrics"]["ttm_cashflow_suppressed_reason"]
            == "quarterly_cashflow_empty"
        )


def test_fetch_annual_financials_quarterly_income_uses_period_keys(monkeypatch):
    quarterly_income_df = pd.DataFrame(
        {
            pd.Timestamp("2026-06-30"): [94_000_000_000.0, 1.57, 1.58],
            pd.Timestamp("2026-03-31"): [95_400_000_000.0, 1.65, 1.66],
            pd.Timestamp("2025-12-31"): [124_300_000_000.0, 2.4, 2.41],
            pd.Timestamp("2025-09-30"): [94_900_000_000.0, 1.64, 1.65],
        },
        index=["Total Revenue", "Basic EPS", "Diluted EPS"],
    )

    class DummyTicker:
        financials = pd.DataFrame()
        balance_sheet = pd.DataFrame()
        cashflow = pd.DataFrame()
        quarterly_financials = quarterly_income_df
        quarterly_cashflow = pd.DataFrame()

    monkeypatch.setattr("value_investor.research.ingest.yf.Ticker", lambda _t: DummyTicker())
    payload = fetch_annual_financials("AAPL")
    assert payload["quarterly_income_source"] == "quarterly_financials"
    assert list(payload["quarterly_income"].keys()) == [
        "2026-06-30",
        "2026-03-31",
        "2025-12-31",
        "2025-09-30",
    ]
    assert payload["quarterly_income"]["2026-06-30"]["Diluted EPS"] == pytest.approx(1.58)


def test_fetch_annual_financials_resolves_quarterly_income_from_alternate_attr(monkeypatch):
    quarterly_income_df = pd.DataFrame(
        {
            pd.Timestamp("2025-04-30"): [315_400_000.0, 0.0648],
            pd.Timestamp("2024-10-31"): [307_900_000.0, 0.0674],
        },
        index=["Total Revenue", "Diluted EPS"],
    )

    class DummyTicker:
        financials = pd.DataFrame()
        balance_sheet = pd.DataFrame()
        cashflow = pd.DataFrame()
        quarterly_financials = pd.DataFrame()
        quarterly_income_stmt = quarterly_income_df
        quarterly_cashflow = pd.DataFrame()

    monkeypatch.setattr("value_investor.research.ingest.yf.Ticker", lambda _t: DummyTicker())
    payload = fetch_annual_financials("MEGP.L")
    assert payload["quarterly_income_source"] == "quarterly_income_stmt"
    assert payload["quarterly_income"]["2025-04-30"]["Diluted EPS"] == pytest.approx(0.0648)


def test_quarterly_income_has_usable_series_requires_eps_or_revenue():
    assert not quarterly_income_has_usable_series({})
    assert not quarterly_income_has_usable_series({"2025-06-30": {"Tax Rate For Calcs": 0.25}})
    assert quarterly_income_has_usable_series({"2025-06-30": {"Diluted EPS": 0.15}})
    assert quarterly_income_has_usable_series({"2025-06-30": {"Total Revenue": 100.0}})


def test_summarize_yahoo_quarterly_for_snapshot_period_labels():
    financials = {
        "quarterly_income": {
            "2025-04-30": {"Diluted EPS": 0.0648, "Total Revenue": 315_400_000.0},
            "2024-10-31": {"Diluted EPS": 0.0674, "Total Revenue": 307_900_000.0},
        },
        "quarterly_cashflow": {
            "2025-04-30": {
                "Operating Cash Flow": 25_200_000.0,
                "Free Cash Flow": 20_000_000.0,
            }
        },
        "cashflow_metrics": {
            "free_cashflow_ttm": 15_600_000.0,
            "ttm_cashflow_suppressed": False,
        },
        "quarterly_income_source": "quarterly_income_stmt",
        "quarterly_cashflow_source": "quarterly_cashflow",
    }
    summary = summarize_yahoo_quarterly_for_snapshot(financials)
    assert summary["quarterly_income"][0]["period_label"] == "2025-04-30"
    assert summary["quarterly_income"][0]["diluted_eps"] == pytest.approx(0.0648)
    assert summary["quarterly_cashflow"][0]["period_label"] == "2025-04-30"
    assert summary["quarterly_cashflow"][0]["free_cashflow"] == pytest.approx(20_000_000.0)
    assert summary["ttm_cashflow"]["free_cashflow_ttm"] == pytest.approx(15_600_000.0)


def test_enrich_screening_snapshot_with_yahoo_quarterly():
    snapshot = {"ticker": "MEGP.L", "signal": "strong_buy"}
    financials = {
        "quarterly_income": {"2025-04-30": {"Diluted EPS": 0.0648}},
        "quarterly_cashflow": {},
        "cashflow_metrics": {
            "ttm_cashflow_suppressed": True,
            "ttm_cashflow_suppressed_reason": "quarterly_cashflow_empty",
        },
    }
    enriched = enrich_screening_snapshot_with_yahoo_quarterly(snapshot, financials)
    assert enriched["yahoo_quarterly"]["quarterly_income"][0]["period_label"] == "2025-04-30"
    assert enriched["yahoo_quarterly"]["ttm_cashflow_suppressed"] is True


def test_eng_20261025_04_enrich_snapshot_backfills_ocf_from_financials_annual():
    """Research ingest must wire Yahoo annual cash-flow rows into screening snapshots."""
    snapshot = {
        "ticker": "MEGP.L",
        "signal": "strong_buy",
        "operating_cashflow": None,
        "free_cashflow": None,
    }
    financials = {
        "ticker": "MEGP.L",
        "quarterly_income": {},
        "quarterly_cashflow": {},
        "cash_flow": {
            "2025": {
                "Operating Cash Flow": 90_762_000.0,
                "Free Cash Flow": 25_153_000.0,
            },
        },
        "cashflow_metrics": {
            "ttm_cashflow_suppressed": True,
            "ttm_cashflow_suppressed_reason": "quarterly_cashflow_empty",
        },
    }
    enriched = enrich_screening_snapshot_with_yahoo_quarterly(snapshot, financials)
    assert enriched["operating_cashflow"] == pytest.approx(90_762_000.0)
    assert enriched["free_cashflow"] == pytest.approx(25_153_000.0)
    assert enriched["cashflow_metrics"]["operating_cashflow"] == pytest.approx(90_762_000.0)


def test_eng_20261025_04_validate_company_metrics_cashflow_against_financials():
    from value_investor.research.ingest import validate_company_metrics_cashflow_against_financials

    financials = {
        "cash_flow": {
            "2025": {"Operating Cash Flow": 90_762_000.0, "Free Cash Flow": 25_153_000.0},
        },
    }
    aligned = validate_company_metrics_cashflow_against_financials(
        {"operating_cashflow": 90_762_000.0, "free_cashflow": 25_153_000.0},
        financials,
    )
    assert aligned["aligned"] is True

    drift = validate_company_metrics_cashflow_against_financials(
        {"operating_cashflow": 1.0, "free_cashflow": 25_153_000.0},
        financials,
    )
    assert drift["aligned"] is False
    assert "operating_cashflow" in drift["mismatches"]


def test_sync_snapshot_fcf_screen_ttm_verification_from_action_note():
    """Ingest must surface unverified screen TTM on ``fcf`` when quarterlies are empty."""
    snapshot = {
        "ticker": "GAMA.L",
        "signal": "hold",
        "fcf": None,
        "action_note": "Hold — neutral timing | FCF filing-aligned $64.1M vs screen TTM $87.6M",
    }
    financials = {
        "ticker": "GAMA.L",
        "quarterly_cashflow": {},
        "cashflow_metrics": {
            "free_cashflow": 64_100_000.0,
            "ttm_cashflow_suppressed": True,
            "ttm_cashflow_suppressed_reason": "quarterly_cashflow_empty",
        },
    }
    enriched = sync_snapshot_fcf_screen_ttm_verification(snapshot, financials)
    assert enriched["fcf"]["screen_ttm_unverified"] is True
    assert enriched["fcf"]["screen_ttm"] == pytest.approx(87_600_000.0)


def test_fetch_annual_financials_resolves_quarterly_cashflow_from_get_cashflow(monkeypatch):
    cashflow_df = pd.DataFrame(
        {"2025": [119_000_000.0]},
        index=["Free Cash Flow"],
    )
    quarterly_cashflow_df = pd.DataFrame(
        {
            pd.Timestamp("2025-06-30"): [214_000_000.0, 92_000_000.0],
            pd.Timestamp("2024-12-31"): [150_000_000.0, 70_000_000.0],
            pd.Timestamp("2024-09-30"): [120_000_000.0, 60_000_000.0],
            pd.Timestamp("2024-06-30"): [110_000_000.0, 55_000_000.0],
        },
        index=["Operating Cash Flow", "Free Cash Flow"],
    )

    class DummyTicker:
        financials = pd.DataFrame()
        balance_sheet = pd.DataFrame()
        cashflow = cashflow_df
        quarterly_cashflow = pd.DataFrame()
        quarterly_cash_flow = pd.DataFrame()

        def get_cashflow(self, *, freq: str = "annual"):
            if freq == "quarterly":
                return quarterly_cashflow_df
            return cashflow_df

    monkeypatch.setattr("value_investor.research.ingest.yf.Ticker", lambda _t: DummyTicker())
    payload = fetch_annual_financials("HIK.L")
    assert payload["quarterly_cashflow_source"] == "get_cashflow(quarterly)"
    assert payload["cashflow_metrics"]["free_cashflow_ttm"] == pytest.approx(277_000_000.0)
    assert "ttm_cashflow_suppressed" not in payload["cashflow_metrics"]


def test_operating_cashflow_aliases_from_yahoo_labels():
    cashflow = pd.DataFrame(
        {"2024": [90_800_000.0], "2023": [70_000_000.0]},
        index=["Operating Cash Flow"],
    )
    metrics = extract_statement_metrics(None, None, cashflow)
    assert metrics["operating_cashflow"] == 90_800_000.0
    assert metrics["operating_cashflow_prev"] == 70_000_000.0


def test_extract_cashflow_metrics_from_financials_annual_json():
    financials = {
        "ticker": "MEGP.L",
        "cash_flow": {
            "2024": {
                "Operating Cash Flow": 90_800_000.0,
                "Free Cash Flow": 55_000_000.0,
            },
            "2023": {
                "Operating Cash Flow": 70_000_000.0,
                "Free Cash Flow": 40_000_000.0,
            },
        },
    }
    metrics = extract_cashflow_metrics_from_annual_financials(financials)
    assert metrics["operating_cashflow"] == 90_800_000.0
    assert metrics["free_cashflow"] == 55_000_000.0
    assert metrics["operating_cashflow_prev"] == 70_000_000.0


def test_apply_cashflow_metrics_fallback_leaves_existing_values():
    payload = {"operating_cashflow": 1.0, "free_cashflow": None}
    financials = {
        "cash_flow": {
            "2024": {"Operating Cash Flow": 90_800_000.0, "Free Cash Flow": 55_000_000.0},
        }
    }
    filled = apply_cashflow_metrics_fallback(payload, financials)
    assert filled == ["free_cashflow"]
    assert payload["operating_cashflow"] == 1.0
    assert payload["free_cashflow"] == 55_000_000.0


def test_apply_cashflow_metrics_fallback_uses_stored_cashflow_metrics():
    """When annual cash_flow rows are absent, use precomputed ``cashflow_metrics``."""
    payload = {"operating_cashflow": None, "free_cashflow": None}
    financials = {
        "ticker": "HIK.L",
        "cash_flow": {},
        "quarterly_cashflow": {},
        "cashflow_metrics": {
            "operating_cashflow": 436_000_000.0,
            "free_cashflow": 119_000_000.0,
            "ttm_cashflow_suppressed": True,
            "ttm_cashflow_suppressed_reason": "quarterly_cashflow_empty",
        },
    }
    filled = apply_cashflow_metrics_fallback(payload, financials)
    assert filled == ["operating_cashflow", "free_cashflow"]
    assert payload["operating_cashflow"] == 436_000_000.0
    assert payload["free_cashflow"] == 119_000_000.0


def test_supplement_company_metrics_cashflow_uk_hik_suppressed_quarterly(tmp_path: Path):
    """UK (.L): backfill OCF/FCF from mirrored financials when Yahoo quarterlies are empty."""
    sources = tmp_path / "research" / "HIK.L" / "sources"
    sources.mkdir(parents=True)
    financials = {
        "ticker": "HIK.L",
        "cash_flow": {
            "2025": {
                "Operating Cash Flow": 436_000_000.0,
                "Capital Expenditure": -317_000_000.0,
                "Free Cash Flow": 119_000_000.0,
            },
        },
        "quarterly_cashflow": {},
        "cashflow_metrics": {
            "operating_cashflow": 436_000_000.0,
            "free_cashflow": 119_000_000.0,
            "ttm_cashflow_suppressed": True,
            "ttm_cashflow_suppressed_reason": "quarterly_cashflow_empty",
        },
    }
    (sources / "financials_annual.json").write_text(json.dumps(financials), encoding="utf-8")

    metrics = CompanyMetrics(
        ticker="HIK.L",
        free_cashflow=119_000_000.0,
        operating_cashflow=None,
    )
    filled = supplement_company_metrics_cashflow(
        metrics,
        sources_dir=sources,
        allow_live_fetch=False,
    )
    assert filled == ["operating_cashflow"]
    assert metrics.operating_cashflow == 436_000_000.0
    assert metrics.free_cashflow == 119_000_000.0
    assert metrics.data_sources["operating_cashflow"] == "yahoo_financials_annual"


def test_supplement_company_metrics_cashflow_megp_uses_cached_financials(tmp_path: Path):
    sources = tmp_path / "research" / "MEGP.L" / "sources"
    sources.mkdir(parents=True)
    financials = {
        "ticker": "MEGP.L",
        "cash_flow": {
            "2024": {"Operating Cash Flow": 90_800_000.0, "Free Cash Flow": 55_000_000.0}
        },
    }
    (sources / "financials_annual.json").write_text(json.dumps(financials), encoding="utf-8")

    metrics = CompanyMetrics(ticker="MEGP.L")
    filled = supplement_company_metrics_cashflow(
        metrics,
        sources_dir=sources,
    )
    assert filled == ["operating_cashflow", "free_cashflow"]
    assert metrics.operating_cashflow == 90_800_000.0
    assert metrics.free_cashflow == 55_000_000.0
    assert metrics.data_sources["operating_cashflow"] == "yahoo_financials_annual"


def test_supplement_company_metrics_cashflow_uses_committed_research_store(
    tmp_path: Path, monkeypatch
):
    """Regression: backfill must read docs/data/research when output/research lacks financials."""
    monkeypatch.chdir(tmp_path)
    sources = tmp_path / "docs" / "data" / "research" / "MEGP.L" / "sources"
    sources.mkdir(parents=True)
    financials = {
        "ticker": "MEGP.L",
        "cash_flow": {
            "2025": {"Operating Cash Flow": 90_762_000.0, "Free Cash Flow": 25_153_000.0},
        },
    }
    (sources / "financials_annual.json").write_text(json.dumps(financials), encoding="utf-8")

    metrics = CompanyMetrics(ticker="MEGP.L", operating_cashflow=None, free_cashflow=None)
    filled = supplement_company_metrics_cashflow(
        metrics,
        output_dir=Path("output"),
        allow_live_fetch=False,
    )
    assert filled == ["operating_cashflow", "free_cashflow"]
    assert metrics.operating_cashflow == 90_762_000.0
    assert metrics.free_cashflow == 25_153_000.0


def test_fetch_cashflow_fallback_uses_committed_research_store(tmp_path: Path, monkeypatch):
    from types import SimpleNamespace

    from value_investor import fetch as fetch_mod

    monkeypatch.chdir(tmp_path)
    sources = tmp_path / "docs" / "data" / "research" / "MEGP.L" / "sources"
    sources.mkdir(parents=True)
    financials = {
        "ticker": "MEGP.L",
        "cash_flow": {
            "2025": {"Operating Cash Flow": 90_762_000.0, "Free Cash Flow": 25_153_000.0}
        },
    }
    (sources / "financials_annual.json").write_text(json.dumps(financials), encoding="utf-8")

    yfinance_calls: list[str] = []

    class DummyTicker:
        def __init__(self, symbol: str):
            yfinance_calls.append(symbol)

        @property
        def info(self):
            return {"longName": "ME Group International plc", "marketCap": 2_000_000}

        @property
        def fast_info(self):
            return SimpleNamespace(market_cap=2_000_000)

        @property
        def balance_sheet(self):
            return None

        @property
        def income_stmt(self):
            return None

        @property
        def cashflow(self):
            return None

        financials = pd.DataFrame()
        quarterly_financials = None

    fetch_mod.fetch_company_metrics._cashflow_fallback_installed = False  # type: ignore[attr-defined]
    install_fetch_cashflow_fallback()

    with patch.object(fetch_mod.yf, "Ticker", side_effect=DummyTicker):
        result = fetch_mod.fetch_company_metrics("MEGP.L")

    assert yfinance_calls == ["MEGP.L"]
    assert result.operating_cashflow == 90_762_000.0
    assert result.free_cashflow == 25_153_000.0


def test_install_fetch_cashflow_fallback_patches_fetch(monkeypatch):
    from value_investor import fetch as fetch_mod

    metrics = CompanyMetrics(ticker="MEGP.L", operating_cashflow=None, free_cashflow=None)

    def fake_fetch(*_args, **_kwargs):
        return metrics

    monkeypatch.setattr(fetch_mod, "fetch_company_metrics", fake_fetch)
    fetch_mod.fetch_company_metrics._cashflow_fallback_installed = False  # type: ignore[attr-defined]

    calls: list[str] = []

    def fake_supplement(m, **_kw):
        calls.append(m.ticker)
        m.operating_cashflow = 90_800_000.0
        return ["operating_cashflow"]

    monkeypatch.setattr(
        "value_investor.research.filings.supplement_company_metrics_cashflow",
        fake_supplement,
    )

    install_fetch_cashflow_fallback()
    result = fetch_mod.fetch_company_metrics("MEGP.L")
    assert result.operating_cashflow == 90_800_000.0
    assert calls == ["MEGP.L"]


def test_fetch_cashflow_fallback_does_not_double_fetch_yfinance(monkeypatch):
    """Regression: patched fetch must not re-open yfinance when OCF is missing."""
    from types import SimpleNamespace

    from value_investor import fetch as fetch_mod

    seen: list[str] = []

    class DummyTicker:
        def __init__(self, symbol: str):
            seen.append(symbol)

        @property
        def info(self):
            return {"longName": "ME Group International plc", "marketCap": 2_000_000}

        @property
        def fast_info(self):
            return SimpleNamespace(market_cap=2_000_000)

        @property
        def balance_sheet(self):
            return None

        @property
        def income_stmt(self):
            return None

        @property
        def cashflow(self):
            return None

        financials = pd.DataFrame()
        quarterly_financials = None

    fetch_mod.fetch_company_metrics._cashflow_fallback_installed = False  # type: ignore[attr-defined]
    install_fetch_cashflow_fallback()

    with patch.object(fetch_mod.yf, "Ticker", side_effect=DummyTicker):
        fetch_mod.fetch_company_metrics("MEGP.L")

    assert seen == ["MEGP.L"]


def test_eng_20261125_03_refresh_sources_persists_fcf_canonical_and_yahoo_delta(tmp_path: Path):
    """ITV-like: filing OCF−CapEx canonical vs divergent Yahoo TTM on overlay payload."""
    sources = tmp_path / "research" / "ITV.L" / "sources"
    sources.mkdir(parents=True)
    financials = {
        "ticker": "ITV.L",
        "cash_flow": {
            "2025": {
                "Operating Cash Flow": 200_000_000.0,
                "Capital Expenditure": -52_000_000.0,
            }
        },
        "quarterly_cashflow": {
            "2025-12-31": {"Free Cash Flow": 52_975_000.0},
            "2025-09-30": {"Free Cash Flow": 52_975_000.0},
            "2025-06-30": {"Free Cash Flow": 52_975_000.0},
            "2025-03-31": {"Free Cash Flow": 52_975_000.0},
        },
        "cashflow_metrics": {},
    }
    (sources / "financials_annual.json").write_text(json.dumps(financials), encoding="utf-8")

    result = refresh_sources_yahoo_cashflow_metrics(ticker="ITV.L", sources_dir=sources)

    assert result["updated"] is True
    overlay = result["fcf_canonical_overlay"]
    assert overlay["filing_aligned"] == pytest.approx(148_000_000.0)
    assert overlay["filing_aligned_source"] == "financials_annual"
    assert overlay["yahoo_ttm"] == pytest.approx(211_900_000.0)
    assert overlay["filing_vs_yahoo_ttm_delta"] == pytest.approx(-63_900_000.0)

    stored = json.loads((sources / "financials_annual.json").read_text(encoding="utf-8"))
    metrics = stored["cashflow_metrics"]
    assert metrics["filing_aligned_fcf_canonical"] == pytest.approx(148_000_000.0)
    assert metrics["filing_vs_yahoo_ttm_delta"] == pytest.approx(-63_900_000.0)
    assert metrics["fcf_canonical_overlay"]["yahoo_ttm"] == pytest.approx(211_900_000.0)


def test_eng_20261125_03_resolve_fcf_canonical_from_ir_statutory_bridge(tmp_path: Path):
    """FGP-style statutory appendix bridge supplies canonical when annual rows omit FCF."""
    sources = tmp_path / "research" / "FGP.L" / "sources"
    sources.mkdir(parents=True)
    (sources / "ir_presentation_metrics.json").write_text(
        json.dumps(
            {
                "ticker": "FGP.L",
                "bridges": [
                    {
                        "bridge_type": "statutory_to_adjusted_cash_flow",
                        "period": "annual",
                        "derived": {
                            "statutory_free_cash_flow_millions": 391.6,
                            "adjusted_free_cash_flow_millions": 73.8,
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    financials = {
        "ticker": "FGP.L",
        "cash_flow": {},
        "cashflow_metrics": {"free_cashflow_ttm": 120_000_000.0},
    }

    overlay = resolve_filing_aligned_fcf_canonical(sources_dir=sources, financials=financials)

    assert overlay["filing_aligned"] == pytest.approx(391_600_000.0)
    assert overlay["filing_aligned_source"] == "ir_presentation_statutory"
    assert overlay["filing_vs_yahoo_ttm_delta"] == pytest.approx(271_600_000.0)


def test_eng_20261125_03_resolve_fcf_canonical_from_filing_interim_highlights(tmp_path: Path):
    """Half-year statutory report prose when Yahoo quarterlies are empty."""
    sources = tmp_path / "research" / "ITV.L" / "sources"
    sources.mkdir(parents=True)
    (sources / "filing_interim_financials.json").write_text(
        json.dumps(
            {
                "ticker": "ITV.L",
                "interim_highlights": {"free_cash_flow_millions": 40.0},
            }
        ),
        encoding="utf-8",
    )
    financials = {
        "ticker": "ITV.L",
        "cash_flow": {},
        "quarterly_cashflow": {},
        "cashflow_metrics": {"free_cashflow_ttm": 87_600_000.0},
    }

    overlay = resolve_filing_aligned_fcf_canonical(sources_dir=sources, financials=financials)

    assert overlay["filing_aligned"] == pytest.approx(40_000_000.0)
    assert overlay["filing_aligned_source"] == "filing_interim_bodies"
    assert overlay["filing_vs_yahoo_ttm_delta"] == pytest.approx(-47_600_000.0)


def test_eng_20260921_04_refresh_sources_yahoo_cashflow_metrics_from_annual_rows(
    tmp_path: Path,
):
    """OCF: mirror Yahoo annual cash_flow rows onto financials + screening snapshot."""
    sources = tmp_path / "research" / "MEGP.L" / "sources"
    sources.mkdir(parents=True)
    financials = {
        "ticker": "MEGP.L",
        "cash_flow": {
            "2025": {
                "Operating Cash Flow": 90_762_000.0,
                "Free Cash Flow": 25_153_000.0,
            },
        },
        "cashflow_metrics": {},
    }
    (sources / "financials_annual.json").write_text(json.dumps(financials), encoding="utf-8")
    (sources / "screening_snapshot.json").write_text(
        json.dumps(
            {
                "ticker": "MEGP.L",
                "operating_cashflow": None,
                "free_cashflow": None,
                "cashflow_metrics": {},
            }
        ),
        encoding="utf-8",
    )

    result = refresh_sources_yahoo_cashflow_metrics(ticker="MEGP.L", sources_dir=sources)

    assert result["updated"] is True
    assert result["operating_cashflow"] == pytest.approx(90_762_000.0)
    stored = json.loads((sources / "financials_annual.json").read_text(encoding="utf-8"))
    assert stored["cashflow_metrics"]["operating_cashflow"] == pytest.approx(90_762_000.0)
    snapshot = json.loads((sources / "screening_snapshot.json").read_text(encoding="utf-8"))
    assert snapshot["operating_cashflow"] == pytest.approx(90_762_000.0)
    assert snapshot["cashflow_metrics"]["operating_cashflow"] == pytest.approx(90_762_000.0)


def test_eng_20260921_04_fetch_backfills_ocf_from_refreshed_financials_annual(
    tmp_path: Path, monkeypatch
):
    """Regression: fetch uses OCF from sources/financials_annual.json when Yahoo cashflow is null."""
    from types import SimpleNamespace

    from value_investor import fetch as fetch_mod

    monkeypatch.chdir(tmp_path)
    sources = tmp_path / "output" / "research" / "MEGP.L" / "sources"
    sources.mkdir(parents=True)
    financials = {
        "ticker": "MEGP.L",
        "cash_flow": {
            "2025": {"Operating Cash Flow": 90_762_000.0, "Free Cash Flow": 25_153_000.0},
        },
    }
    (sources / "financials_annual.json").write_text(json.dumps(financials), encoding="utf-8")
    refresh_sources_yahoo_cashflow_metrics(ticker="MEGP.L", sources_dir=sources)

    class DummyTicker:
        @property
        def info(self):
            return {"longName": "ME Group International plc", "marketCap": 2_000_000}

        @property
        def fast_info(self):
            return SimpleNamespace(market_cap=2_000_000)

        @property
        def balance_sheet(self):
            return None

        @property
        def income_stmt(self):
            return None

        @property
        def cashflow(self):
            return None

        financials = pd.DataFrame()
        quarterly_financials = None

    fetch_mod.fetch_company_metrics._cashflow_fallback_installed = False  # type: ignore[attr-defined]
    install_fetch_cashflow_fallback()

    with patch.object(fetch_mod.yf, "Ticker", lambda _sym: DummyTicker()):
        metrics = fetch_mod.fetch_company_metrics("MEGP.L")

    assert metrics.operating_cashflow == pytest.approx(90_762_000.0)
    assert metrics.free_cashflow == pytest.approx(25_153_000.0)
    assert metrics.data_sources.get("operating_cashflow") == "yahoo_financials_annual"


def test_eng_20260923_03_install_fetch_chains_when_ingest_patch_active():
    """Filings wrapper must stack on ingest so per-ticker sources_dir backfill always runs."""
    from value_investor import fetch as fetch_mod

    ingest_calls: list[str] = []

    def fake_ingest_wrapper(
        ticker: str,
        name: str | None = None,
        sector: str | None = None,
        *,
        market: str | None = None,
    ):
        ingest_calls.append(ticker)
        return CompanyMetrics(ticker=ticker.strip().upper())

    fake_ingest_wrapper._cashflow_fallback_installed = True  # type: ignore[attr-defined]
    fetch_mod.fetch_company_metrics = fake_ingest_wrapper

    install_fetch_cashflow_fallback()
    outer = fetch_mod.fetch_company_metrics
    assert outer is not fake_ingest_wrapper
    assert getattr(outer, "_filings_cashflow_fallback_installed", False)

    outer("MEGP.L")
    assert ingest_calls == ["MEGP.L"]


def test_eng_20260923_03_fetch_backfills_ocf_from_annual_rows_without_cashflow_metrics_block(
    tmp_path: Path, monkeypatch
):
    """Regression: merge Yahoo ``cash_flow`` rows when ``cashflow_metrics`` on disk is empty."""
    from types import SimpleNamespace

    import value_investor.research.ingest  # noqa: F401
    from value_investor import fetch as fetch_mod

    monkeypatch.chdir(tmp_path)
    sources = tmp_path / "output" / "research" / "MEGP.L" / "sources"
    sources.mkdir(parents=True)
    financials = {
        "ticker": "MEGP.L",
        "cash_flow": {
            "2025": {"Operating Cash Flow": 90_762_000.0, "Free Cash Flow": 25_153_000.0},
        },
        "cashflow_metrics": {},
    }
    (sources / "financials_annual.json").write_text(json.dumps(financials), encoding="utf-8")

    class DummyTicker:
        @property
        def info(self):
            return {"longName": "ME Group International plc", "marketCap": 2_000_000}

        @property
        def fast_info(self):
            return SimpleNamespace(market_cap=2_000_000)

        @property
        def balance_sheet(self):
            return None

        @property
        def income_stmt(self):
            return None

        @property
        def cashflow(self):
            return None

        financials = pd.DataFrame()
        quarterly_financials = None

    fetch_mod.fetch_company_metrics._cashflow_fallback_installed = False  # type: ignore[attr-defined]
    install_fetch_cashflow_fallback()

    with patch.object(fetch_mod.yf, "Ticker", lambda _sym: DummyTicker()):
        metrics = fetch_mod.fetch_company_metrics("MEGP.L")

    assert metrics.operating_cashflow == pytest.approx(90_762_000.0)
    assert metrics.free_cashflow == pytest.approx(25_153_000.0)
    assert metrics.data_sources.get("operating_cashflow") == "yahoo_financials_annual"


def test_eng_20260927_01_fetch_backfills_ocf_when_output_cache_lacks_operating_cashflow(
    tmp_path: Path, monkeypatch
):
    """Regression: prefer committed financials when output mirror has cash_flow but no OCF."""
    from types import SimpleNamespace

    from value_investor import fetch as fetch_mod

    monkeypatch.chdir(tmp_path)
    output_sources = tmp_path / "output" / "research" / "MEGP.L" / "sources"
    output_sources.mkdir(parents=True)
    stale_financials = {
        "ticker": "MEGP.L",
        "cash_flow": {"2025": {"Free Cash Flow": 25_153_000.0}},
        "cashflow_metrics": {},
    }
    (output_sources / "financials_annual.json").write_text(
        json.dumps(stale_financials), encoding="utf-8"
    )

    committed_sources = tmp_path / "docs" / "data" / "research" / "MEGP.L" / "sources"
    committed_sources.mkdir(parents=True)
    committed_financials = {
        "ticker": "MEGP.L",
        "cash_flow": {
            "2025": {
                "Operating Cash Flow": 90_762_000.0,
                "Free Cash Flow": 25_153_000.0,
            },
        },
        "cashflow_metrics": {
            "operating_cashflow": 90_762_000.0,
            "free_cashflow": 25_153_000.0,
        },
    }
    (committed_sources / "financials_annual.json").write_text(
        json.dumps(committed_financials), encoding="utf-8"
    )

    class DummyTicker:
        @property
        def info(self):
            return {"longName": "ME Group International plc", "marketCap": 2_000_000}

        @property
        def fast_info(self):
            return SimpleNamespace(market_cap=2_000_000)

        @property
        def balance_sheet(self):
            return None

        @property
        def income_stmt(self):
            return None

        @property
        def cashflow(self):
            return None

        financials = pd.DataFrame()
        quarterly_financials = None

    fetch_mod.fetch_company_metrics._cashflow_fallback_installed = False  # type: ignore[attr-defined]
    install_fetch_cashflow_fallback()

    with patch.object(fetch_mod.yf, "Ticker", lambda _sym: DummyTicker()):
        metrics = fetch_mod.fetch_company_metrics("MEGP.L")

    assert metrics.operating_cashflow == pytest.approx(90_762_000.0)
    assert metrics.free_cashflow == pytest.approx(25_153_000.0)
    assert metrics.data_sources.get("operating_cashflow") == "yahoo_financials_annual"


def test_eng_20261220_03_fetch_megp_annual_ocf_when_yahoo_info_free_cashflow_is_ttm(
    tmp_path: Path, monkeypatch
):
    """Regression: quote-summary TTM ``freeCashflow`` must not block annual OCF/FCF backfill."""
    from types import SimpleNamespace

    from value_investor import fetch as fetch_mod

    monkeypatch.chdir(tmp_path)
    sources = tmp_path / "output" / "research" / "MEGP.L" / "sources"
    sources.mkdir(parents=True)
    financials = {
        "ticker": "MEGP.L",
        "cash_flow": {
            "2025": {
                "Operating Cash Flow": 90_762_000.0,
                "Free Cash Flow": 25_153_000.0,
            },
        },
        "quarterly_cashflow": {
            "2026-04-30": {
                "Operating Cash Flow": 87_660_000.0,
                "Free Cash Flow": 16_963_000.0,
            }
        },
        "quarterly_cashflow_source": "get_cashflow(trailing)",
        "cashflow_metrics": {
            "operating_cashflow": 90_762_000.0,
            "free_cashflow": 25_153_000.0,
            "operating_cashflow_ttm": 87_660_000.0,
            "free_cashflow_ttm": 16_963_000.0,
        },
    }
    (sources / "financials_annual.json").write_text(json.dumps(financials), encoding="utf-8")

    class DummyTicker:
        @property
        def info(self):
            return {
                "longName": "ME Group International plc",
                "marketCap": 2_000_000_000.0,
                "freeCashflow": 16_963_000.0,
            }

        @property
        def fast_info(self):
            return SimpleNamespace(market_cap=2_000_000_000.0)

        @property
        def balance_sheet(self):
            return None

        @property
        def income_stmt(self):
            return None

        @property
        def cashflow(self):
            return None

        financials = pd.DataFrame()
        quarterly_financials = None

    fetch_mod.fetch_company_metrics._cashflow_fallback_installed = False  # type: ignore[attr-defined]
    install_fetch_cashflow_fallback()

    with patch.object(fetch_mod.yf, "Ticker", lambda _sym: DummyTicker()):
        metrics = fetch_mod.fetch_company_metrics("MEGP.L")

    assert metrics.operating_cashflow == pytest.approx(90_762_000.0)
    assert metrics.free_cashflow == pytest.approx(25_153_000.0)
    assert metrics.data_sources.get("operating_cashflow") == "yahoo_financials_annual"
    assert metrics.data_sources.get("free_cashflow") == "yahoo_financials_annual"


def test_eng_20261230_02_ingest_refresh_then_fetch_backfills_megp_cashflow(
    tmp_path: Path, monkeypatch
):
    """Regression (eng-20261230-02): ingest refresh + fetch backfill OCF/FCF when Yahoo cashflow is null."""
    from types import SimpleNamespace

    from value_investor import fetch as fetch_mod
    from value_investor.models.piotroski import PiotroskiFScoreModel

    monkeypatch.chdir(tmp_path)
    sources = tmp_path / "output" / "research" / "MEGP.L" / "sources"
    sources.mkdir(parents=True)
    financials = {
        "ticker": "MEGP.L",
        "cash_flow": {
            "2025": {
                "Operating Cash Flow": 90_762_000.0,
                "Free Cash Flow": 25_153_000.0,
            },
        },
    }
    (sources / "financials_annual.json").write_text(json.dumps(financials), encoding="utf-8")

    refresh = refresh_sources_yahoo_cashflow_metrics(ticker="MEGP.L", sources_dir=sources)
    assert refresh["updated"] is True
    assert refresh["operating_cashflow"] == pytest.approx(90_762_000.0)

    class DummyTicker:
        @property
        def info(self):
            return {
                "longName": "ME Group International plc",
                "marketCap": 2_000_000_000.0,
                "netIncomeToCommon": 56_572_000.0,
            }

        @property
        def fast_info(self):
            return SimpleNamespace(market_cap=2_000_000_000.0)

        @property
        def balance_sheet(self):
            return None

        @property
        def income_stmt(self):
            return None

        @property
        def cashflow(self):
            return None

        financials = pd.DataFrame()
        quarterly_financials = None

    fetch_mod.fetch_company_metrics._cashflow_fallback_installed = False  # type: ignore[attr-defined]
    install_fetch_cashflow_fallback()

    with patch.object(fetch_mod.yf, "Ticker", lambda _sym: DummyTicker()):
        metrics = fetch_mod.fetch_company_metrics("MEGP.L")

    assert metrics.operating_cashflow == pytest.approx(90_762_000.0)
    assert metrics.free_cashflow == pytest.approx(25_153_000.0)
    assert metrics.data_sources.get("operating_cashflow") == "yahoo_financials_annual"
    assert metrics.data_sources.get("free_cashflow") == "yahoo_financials_annual"

    row = metrics.to_dict()
    row["net_income"] = 56_572_000.0
    piotroski = PiotroskiFScoreModel().evaluate(row)
    components = (piotroski.details or {}).get("components") or []
    assert any(
        c.get("name") == "positive operating cash flow" and c.get("passed") for c in components
    )


def test_eng_20261230_02_supplement_uses_richest_annual_when_caller_passes_thin_financials(
    tmp_path: Path,
    monkeypatch,
):
    """Prefer merged committed annual JSON when ingest hands in a thin ``financials`` payload."""
    monkeypatch.chdir(tmp_path)
    output_sources = tmp_path / "output" / "research" / "MEGP.L" / "sources"
    output_sources.mkdir(parents=True)
    thin = {
        "ticker": "MEGP.L",
        "cash_flow": {"2025": {"Free Cash Flow": 12_000_000.0}},
        "cashflow_metrics": {},
    }
    (output_sources / "financials_annual.json").write_text(json.dumps(thin), encoding="utf-8")

    committed_sources = tmp_path / "docs" / "data" / "research" / "MEGP.L" / "sources"
    committed_sources.mkdir(parents=True)
    rich = {
        "ticker": "MEGP.L",
        "cash_flow": {
            "2025": {
                "Operating Cash Flow": 90_762_000.0,
                "Free Cash Flow": 25_153_000.0,
            },
        },
    }
    (committed_sources / "financials_annual.json").write_text(json.dumps(rich), encoding="utf-8")

    metrics = CompanyMetrics(ticker="MEGP.L", operating_cashflow=None, free_cashflow=None)
    filled = supplement_company_metrics_cashflow(
        metrics,
        financials=thin,
        ticker="MEGP.L",
        output_dir=Path("output"),
        allow_live_fetch=False,
    )

    assert "operating_cashflow" in filled
    assert "free_cashflow" in filled
    assert metrics.operating_cashflow == pytest.approx(90_762_000.0)
    assert metrics.free_cashflow == pytest.approx(25_153_000.0)


def test_eng_20261222_03_fetch_syncs_megp_ocf_from_financials_annual_when_yahoo_empty(
    tmp_path: Path, monkeypatch
):
    """Regression (eng-20261222-03): MEGP-style annual cash-flow JSON backfills fetch when Yahoo is empty."""
    from types import SimpleNamespace

    from value_investor import fetch as fetch_mod

    monkeypatch.chdir(tmp_path)
    sources = tmp_path / "output" / "research" / "MEGP.L" / "sources"
    sources.mkdir(parents=True)
    financials = {
        "ticker": "MEGP.L",
        "cash_flow": {
            "2025": {
                "Operating Cash Flow": 90_762_000.0,
                "Free Cash Flow": 25_153_000.0,
            },
        },
        "cashflow_metrics": {
            "operating_cashflow": 90_762_000.0,
            "free_cashflow": 25_153_000.0,
        },
    }
    (sources / "financials_annual.json").write_text(json.dumps(financials), encoding="utf-8")

    class DummyTicker:
        @property
        def info(self):
            return {
                "longName": "ME Group International plc",
                "marketCap": 2_000_000,
                "freeCashflow": 16_963_000.0,
            }

        @property
        def fast_info(self):
            return SimpleNamespace(market_cap=2_000_000)

        @property
        def balance_sheet(self):
            return None

        @property
        def income_stmt(self):
            return None

        @property
        def cashflow(self):
            return None

        financials = pd.DataFrame()
        quarterly_financials = None

    fetch_mod.fetch_company_metrics._cashflow_fallback_installed = False  # type: ignore[attr-defined]
    install_fetch_cashflow_fallback()

    with patch.object(fetch_mod.yf, "Ticker", lambda _sym: DummyTicker()):
        metrics = fetch_mod.fetch_company_metrics("MEGP.L")

    assert metrics.operating_cashflow == pytest.approx(90_762_000.0)
    assert metrics.free_cashflow == pytest.approx(25_153_000.0)
    assert metrics.data_sources.get("operating_cashflow") == "yahoo_financials_annual"
    assert metrics.data_sources.get("free_cashflow") == "yahoo_financials_annual"


def test_eng_20261222_03_camelcase_cash_flow_rows_reconcile_annual_fcf(tmp_path: Path, monkeypatch):
    """Regression (eng-20261222-03): yfinance camelCase annual rows override quote-summary TTM FCF."""
    from types import SimpleNamespace

    from value_investor import fetch as fetch_mod

    monkeypatch.chdir(tmp_path)
    sources = tmp_path / "output" / "research" / "MEGP.L" / "sources"
    sources.mkdir(parents=True)
    financials = {
        "ticker": "MEGP.L",
        "cash_flow": {
            "2025": {
                "OperatingCashFlow": 90_762_000.0,
                "FreeCashFlow": 25_153_000.0,
            },
        },
        "cashflow_metrics": {},
    }
    (sources / "financials_annual.json").write_text(json.dumps(financials), encoding="utf-8")

    class DummyTicker:
        @property
        def info(self):
            return {"marketCap": 2_000_000, "freeCashflow": 10_000_000.0}

        @property
        def fast_info(self):
            return SimpleNamespace(market_cap=2_000_000)

        @property
        def balance_sheet(self):
            return None

        @property
        def income_stmt(self):
            return None

        @property
        def cashflow(self):
            return None

        financials = pd.DataFrame()
        quarterly_financials = None

    fetch_mod.fetch_company_metrics._cashflow_fallback_installed = False  # type: ignore[attr-defined]
    install_fetch_cashflow_fallback()

    with patch.object(fetch_mod.yf, "Ticker", lambda _sym: DummyTicker()):
        metrics = fetch_mod.fetch_company_metrics("MEGP.L")

    assert metrics.operating_cashflow == pytest.approx(90_762_000.0)
    assert metrics.free_cashflow == pytest.approx(25_153_000.0)
    assert metrics.data_sources.get("free_cashflow") == "yahoo_financials_annual"


def test_eng_20261220_03_refresh_financials_cashflow_metrics_after_carry_forward():
    """Regression: carried-forward annual OCF must land in ``cashflow_metrics`` for fetch/TTL."""
    new_fetch = {
        "ticker": "MEGP.L",
        "cash_flow": {"2025": {"Free Cash Flow": 25_153_000.0}},
        "quarterly_cashflow": {
            "2026-04-30": {
                "Operating Cash Flow": 87_660_000.0,
                "Free Cash Flow": 16_963_000.0,
            }
        },
        "quarterly_cashflow_source": "get_cashflow(trailing)",
        "cashflow_metrics": {
            "free_cashflow": 25_153_000.0,
            "free_cashflow_ttm": 16_963_000.0,
        },
    }
    previous = {
        "ticker": "MEGP.L",
        "cash_flow": {
            "2025": {
                "Operating Cash Flow": 90_762_000.0,
                "Free Cash Flow": 25_153_000.0,
            }
        },
        "cashflow_metrics": {"operating_cashflow": 90_762_000.0, "free_cashflow": 25_153_000.0},
    }
    from value_investor.vendor_row_carry_forward import carry_forward_vendor_rows

    merged = carry_forward_vendor_rows(previous, new_fetch)
    assert "Operating Cash Flow" in (merged["cash_flow"].get("2025") or {})
    assert (merged.get("cashflow_metrics") or {}).get("operating_cashflow") is None

    refreshed = refresh_financials_cashflow_metrics(merged)
    metrics = refreshed["cashflow_metrics"]
    assert metrics["operating_cashflow"] == pytest.approx(90_762_000.0)
    assert metrics["free_cashflow"] == pytest.approx(25_153_000.0)
    assert metrics["operating_cashflow_ttm"] == pytest.approx(87_660_000.0)
    assert metrics["free_cashflow_ttm"] == pytest.approx(16_963_000.0)


def test_fetch_annual_financials_normalizes_camelcase_annual_cashflow(monkeypatch):
    cashflow_df = pd.DataFrame(
        {"2025": [90_762_000.0, 25_153_000.0]},
        index=["OperatingCashFlow", "FreeCashFlow"],
    )

    class DummyTicker:
        financials = pd.DataFrame()
        balance_sheet = pd.DataFrame()
        cashflow = cashflow_df
        quarterly_financials = None
        quarterly_cashflow = pd.DataFrame()

    monkeypatch.setattr("value_investor.research.ingest.yf.Ticker", lambda _t: DummyTicker())
    payload = fetch_annual_financials("MEGP.L")
    latest = payload["cash_flow"]["2025"]
    assert latest["Operating Cash Flow"] == pytest.approx(90_762_000.0)
    assert payload["cashflow_metrics"]["operating_cashflow"] == pytest.approx(90_762_000.0)
    assert payload["cashflow_metrics"]["free_cashflow"] == pytest.approx(25_153_000.0)


def test_eng_20261011_03_ingest_backfills_ocf_from_cashflow_metrics_json(
    tmp_path: Path, monkeypatch
):
    """Regression: prefer committed ``cashflow_metrics`` OCF when output JSON lacks OCF rows."""
    from types import SimpleNamespace

    from value_investor import fetch as fetch_mod
    from value_investor.research.ingest import (
        _resolve_cached_annual_financials,
    )
    from value_investor.research.ingest import (
        supplement_company_metrics_cashflow as ingest_supplement,
    )

    monkeypatch.chdir(tmp_path)
    output_sources = tmp_path / "output" / "research" / "BLND.L" / "sources"
    output_sources.mkdir(parents=True)
    stale_financials = {
        "ticker": "BLND.L",
        "cash_flow": {"2025": {"Free Cash Flow": 12_000_000.0}},
        "cashflow_metrics": {},
    }
    (output_sources / "financials_annual.json").write_text(
        json.dumps(stale_financials), encoding="utf-8"
    )

    committed_sources = tmp_path / "docs" / "data" / "research" / "BLND.L" / "sources"
    committed_sources.mkdir(parents=True)
    committed_financials = {
        "ticker": "BLND.L",
        "cashflow_metrics": {
            "operating_cashflow": 88_500_000.0,
            "free_cashflow": 12_000_000.0,
        },
    }
    (committed_sources / "financials_annual.json").write_text(
        json.dumps(committed_financials), encoding="utf-8"
    )

    resolved = _resolve_cached_annual_financials("BLND.L", output_dir=Path("output"))
    assert resolved is not None
    assert resolved.get("cashflow_metrics", {}).get("operating_cashflow") == pytest.approx(
        88_500_000.0
    )

    metrics = CompanyMetrics(ticker="BLND.L", operating_cashflow=None, free_cashflow=None)
    filled = ingest_supplement(metrics, output_dir=Path("output"), allow_live_fetch=False)
    assert filled == ["operating_cashflow", "free_cashflow"]
    assert metrics.operating_cashflow == pytest.approx(88_500_000.0)
    assert metrics.free_cashflow == pytest.approx(12_000_000.0)

    class DummyTicker:
        @property
        def info(self):
            return {"longName": "British Land Company plc", "marketCap": 4_000_000_000}

        @property
        def fast_info(self):
            return SimpleNamespace(market_cap=4_000_000_000)

        @property
        def balance_sheet(self):
            return None

        @property
        def income_stmt(self):
            return None

        @property
        def cashflow(self):
            return None

        financials = pd.DataFrame()
        quarterly_financials = None

    fetch_mod.fetch_company_metrics._cashflow_fallback_installed = False  # type: ignore[attr-defined]
    from value_investor.research.ingest import install_fetch_cashflow_fallback as ingest_install

    ingest_install()

    with patch.object(fetch_mod.yf, "Ticker", lambda _sym: DummyTicker()):
        fetched = fetch_mod.fetch_company_metrics("BLND.L")

    assert fetched.operating_cashflow == pytest.approx(88_500_000.0)
    assert fetched.free_cashflow == pytest.approx(12_000_000.0)
    assert fetched.data_sources.get("operating_cashflow") == "yahoo_financials_annual"


def test_eng_20261028_03_supplement_backfills_ocf_from_sec_companyfacts(tmp_path: Path):
    """Regression: filed SEC XBRL OCF fills CompanyMetrics when Yahoo annual rows omit it."""
    from value_investor.research.sec_companyfacts import SOURCE_FILENAME, build_companyfacts_source

    sources = tmp_path / "research" / "CCEP.L" / "sources"
    sources.mkdir(parents=True)
    financials = {
        "ticker": "CCEP.L",
        "cash_flow": {
            "2025": {"Free Cash Flow": 1_680_000_000.0, "Capital Expenditure": -920_000_000.0}
        },
        "cashflow_metrics": {"free_cashflow": 1_680_000_000.0},
    }
    (sources / "financials_annual.json").write_text(json.dumps(financials), encoding="utf-8")

    sec_payload = {
        "facts": {
            "us-gaap": {
                "NetCashProvidedByUsedInOperatingActivities": {
                    "units": {
                        "USD": [
                            {
                                "start": "2024-01-01",
                                "end": "2024-12-31",
                                "val": 2_600_000_000.0,
                                "form": "10-K",
                                "fp": "FY",
                                "filed": "2025-02-15",
                                "accn": "prior",
                            },
                            {
                                "start": "2025-01-01",
                                "end": "2025-12-31",
                                "val": 2_800_000_000.0,
                                "form": "10-K",
                                "fp": "FY",
                                "filed": "2026-02-15",
                                "accn": "latest",
                            },
                        ]
                    }
                },
                "PaymentsToAcquirePropertyPlantAndEquipment": {
                    "units": {
                        "USD": [
                            {
                                "start": "2025-01-01",
                                "end": "2025-12-31",
                                "val": 920_000_000.0,
                                "form": "10-K",
                                "fp": "FY",
                                "filed": "2026-02-15",
                                "accn": "latest",
                            }
                        ]
                    }
                },
            }
        }
    }
    companyfacts = build_companyfacts_source(sec_payload, ticker="CCEP.L", cik=123)
    (sources / SOURCE_FILENAME).write_text(json.dumps(companyfacts), encoding="utf-8")

    metrics = CompanyMetrics(
        ticker="CCEP.L", operating_cashflow=None, free_cashflow=1_680_000_000.0
    )
    filled = supplement_company_metrics_cashflow(
        metrics,
        sources_dir=sources,
        allow_live_fetch=False,
    )
    assert filled == ["operating_cashflow", "free_cashflow"]
    assert metrics.operating_cashflow == pytest.approx(2_800_000_000.0)
    assert metrics.free_cashflow == pytest.approx(1_880_000_000.0)
    assert metrics.data_sources.get("free_cashflow") == "sec_companyfacts"


def test_eng_20261028_03_refresh_sources_mirrors_filing_ocf_onto_financials(tmp_path: Path):
    """Ingest refresh must persist filing-derived OCF on financials_annual for fetch backfill."""
    from value_investor.research.sec_companyfacts import SOURCE_FILENAME, build_companyfacts_source

    sources = tmp_path / "research" / "CCEP.L" / "sources"
    sources.mkdir(parents=True)
    financials = {
        "ticker": "CCEP.L",
        "cash_flow": {"2025": {"Free Cash Flow": 1_680_000_000.0}},
        "cashflow_metrics": {},
    }
    (sources / "financials_annual.json").write_text(json.dumps(financials), encoding="utf-8")
    sec_payload = {
        "facts": {
            "us-gaap": {
                "NetCashProvidedByUsedInOperatingActivities": {
                    "units": {
                        "USD": [
                            {
                                "start": "2025-01-01",
                                "end": "2025-12-31",
                                "val": 2_800_000_000.0,
                                "form": "10-K",
                                "fp": "FY",
                                "filed": "2026-02-15",
                                "accn": "latest",
                            }
                        ]
                    }
                }
            }
        }
    }
    (sources / SOURCE_FILENAME).write_text(
        json.dumps(build_companyfacts_source(sec_payload, ticker="CCEP.L", cik=123)),
        encoding="utf-8",
    )

    result = refresh_sources_yahoo_cashflow_metrics(ticker="CCEP.L", sources_dir=sources)
    assert result["updated"] is True
    stored = json.loads((sources / "financials_annual.json").read_text(encoding="utf-8"))
    assert stored["cashflow_metrics"]["operating_cashflow"] == pytest.approx(2_800_000_000.0)


def test_eng_20261028_03_pick_financials_prefers_payload_with_ocf_when_supplied_stale(
    tmp_path: Path, monkeypatch
):
    """When caller passes stale financials, still prefer a cached JSON that has OCF."""
    monkeypatch.chdir(tmp_path)
    output_sources = tmp_path / "output" / "research" / "MEGP.L" / "sources"
    output_sources.mkdir(parents=True)
    stale = {
        "ticker": "MEGP.L",
        "cash_flow": {"2025": {"Free Cash Flow": 25_153_000.0}},
        "cashflow_metrics": {},
    }
    (output_sources / "financials_annual.json").write_text(json.dumps(stale), encoding="utf-8")

    committed = tmp_path / "docs" / "data" / "research" / "MEGP.L" / "sources"
    committed.mkdir(parents=True)
    good = {
        "ticker": "MEGP.L",
        "cashflow_metrics": {
            "operating_cashflow": 90_762_000.0,
            "free_cashflow": 25_153_000.0,
        },
    }
    (committed / "financials_annual.json").write_text(json.dumps(good), encoding="utf-8")

    metrics = CompanyMetrics(ticker="MEGP.L", operating_cashflow=None, free_cashflow=None)
    filled = supplement_company_metrics_cashflow(
        metrics,
        financials=stale,
        output_dir=Path("output"),
        allow_live_fetch=False,
    )
    assert filled == ["operating_cashflow", "free_cashflow"]
    assert metrics.operating_cashflow == pytest.approx(90_762_000.0)


def test_eng_20261101_01_supplement_coerces_structured_cashflow_metrics(tmp_path: Path):
    """Regression: filing-style ``{value: ...}`` OCF in annual JSON fills CompanyMetrics."""
    sources = tmp_path / "research" / "JSON.L" / "sources"
    sources.mkdir(parents=True)
    financials = {
        "ticker": "JSON.L",
        "cash_flow": {},
        "cashflow_metrics": {
            "operating_cashflow": {"value": 90_762_000.0, "concept": "ifrs-full:NetCash"},
            "free_cashflow": {"value": 25_153_000.0},
        },
    }
    (sources / "financials_annual.json").write_text(json.dumps(financials), encoding="utf-8")

    metrics = CompanyMetrics(ticker="JSON.L", operating_cashflow=None, free_cashflow=None)
    filled = supplement_company_metrics_cashflow(
        metrics,
        sources_dir=sources,
        allow_live_fetch=False,
    )
    assert filled == ["operating_cashflow", "free_cashflow"]
    assert metrics.operating_cashflow == pytest.approx(90_762_000.0)
    assert metrics.free_cashflow == pytest.approx(25_153_000.0)
    assert metrics.data_sources.get("operating_cashflow") == "yahoo_financials_annual"


def test_eng_20261221_03_fetch_backfills_structured_cash_flow_rows(tmp_path: Path, monkeypatch):
    """Regression (eng-20261221-03): filing-style cash_flow rows backfill fetch when yfinance is empty."""
    from types import SimpleNamespace

    from value_investor import fetch as fetch_mod

    monkeypatch.chdir(tmp_path)
    sources = tmp_path / "output" / "research" / "JSON.L" / "sources"
    sources.mkdir(parents=True)
    financials = {
        "ticker": "JSON.L",
        "cash_flow": {
            "2025": {
                "Operating Cash Flow": {
                    "value": 90_762_000.0,
                    "concept": "ifrs-full:NetCashFromOperatingActivities",
                },
                "Free Cash Flow": {"value": 25_153_000.0},
            },
        },
        "cashflow_metrics": {},
    }
    (sources / "financials_annual.json").write_text(json.dumps(financials), encoding="utf-8")

    class DummyTicker:
        @property
        def info(self):
            return {"longName": "JSON Fixture plc", "marketCap": 2_000_000}

        @property
        def fast_info(self):
            return SimpleNamespace(market_cap=2_000_000)

        @property
        def balance_sheet(self):
            return None

        @property
        def income_stmt(self):
            return None

        @property
        def cashflow(self):
            return None

        financials = pd.DataFrame()
        quarterly_financials = None

    fetch_mod.fetch_company_metrics._cashflow_fallback_installed = False  # type: ignore[attr-defined]
    install_fetch_cashflow_fallback()

    with patch.object(fetch_mod.yf, "Ticker", lambda _sym: DummyTicker()):
        fetched = fetch_mod.fetch_company_metrics("JSON.L")

    assert fetched.operating_cashflow == pytest.approx(90_762_000.0)
    assert fetched.free_cashflow == pytest.approx(25_153_000.0)
    assert fetched.data_sources.get("operating_cashflow") == "yahoo_financials_annual"
    assert fetched.data_sources.get("free_cashflow") == "yahoo_financials_annual"


def test_eng_20261101_01_fetch_backfills_ocf_from_screening_snapshot_json(
    tmp_path: Path, monkeypatch
):
    """Regression: cached ``screening_snapshot.json`` OCF backfills fetch when annual rows are empty."""
    from types import SimpleNamespace

    from value_investor import fetch as fetch_mod

    monkeypatch.chdir(tmp_path)
    sources = tmp_path / "output" / "research" / "JSON.L" / "sources"
    sources.mkdir(parents=True)
    financials = {
        "ticker": "JSON.L",
        "cash_flow": {"2025": {"Free Cash Flow": 25_153_000.0}},
        "cashflow_metrics": {},
    }
    (sources / "financials_annual.json").write_text(json.dumps(financials), encoding="utf-8")
    snapshot = {
        "ticker": "JSON.L",
        "operating_cashflow": 90_762_000.0,
        "free_cashflow": 25_153_000.0,
        "cashflow_metrics": {"operating_cashflow": 90_762_000.0},
    }
    (sources / "screening_snapshot.json").write_text(json.dumps(snapshot), encoding="utf-8")

    class DummyTicker:
        @property
        def info(self):
            return {"longName": "JSON Fixture plc", "marketCap": 2_000_000}

        @property
        def fast_info(self):
            return SimpleNamespace(market_cap=2_000_000)

        @property
        def balance_sheet(self):
            return None

        @property
        def income_stmt(self):
            return None

        @property
        def cashflow(self):
            return None

        financials = pd.DataFrame()
        quarterly_financials = None

    fetch_mod.fetch_company_metrics._cashflow_fallback_installed = False  # type: ignore[attr-defined]
    install_fetch_cashflow_fallback()

    with patch.object(fetch_mod.yf, "Ticker", lambda _sym: DummyTicker()):
        fetched = fetch_mod.fetch_company_metrics("JSON.L")

    assert fetched.operating_cashflow == pytest.approx(90_762_000.0)
    assert fetched.free_cashflow == pytest.approx(25_153_000.0)
    assert fetched.data_sources.get("operating_cashflow") == "yahoo_financials_annual"


def test_eng_20261107_03_fetch_backfills_ocf_from_ifrs_yahoo_cash_flow_rows(
    tmp_path: Path, monkeypatch
):
    """Regression: IFRS Yahoo annual rows backfill fetch when yfinance cashflow is null."""
    from types import SimpleNamespace

    from value_investor import fetch as fetch_mod

    monkeypatch.chdir(tmp_path)
    sources = tmp_path / "output" / "research" / "BLND.L" / "sources"
    sources.mkdir(parents=True)
    financials = {
        "ticker": "BLND.L",
        "cash_flow": {
            "2025": {
                "Free Cash Flow": 12_000_000.0,
                "Cash Flowsfromusedin Operating Activities Direct": 309_000_000.0,
                "Classesof Cash Receiptsfrom Operating Activities": 532_000_000.0,
            },
        },
        "cashflow_metrics": {},
    }
    (sources / "financials_annual.json").write_text(json.dumps(financials), encoding="utf-8")

    class DummyTicker:
        @property
        def info(self):
            return {"longName": "British Land Company plc", "marketCap": 4_000_000_000}

        @property
        def fast_info(self):
            return SimpleNamespace(market_cap=4_000_000_000)

        @property
        def balance_sheet(self):
            return None

        @property
        def income_stmt(self):
            return None

        @property
        def cashflow(self):
            return None

        financials = pd.DataFrame()
        quarterly_financials = None

    fetch_mod.fetch_company_metrics._cashflow_fallback_installed = False  # type: ignore[attr-defined]
    install_fetch_cashflow_fallback()

    with patch.object(fetch_mod.yf, "Ticker", lambda _sym: DummyTicker()):
        fetched = fetch_mod.fetch_company_metrics("BLND.L")

    assert fetched.operating_cashflow == pytest.approx(309_000_000.0)
    assert fetched.free_cashflow == pytest.approx(12_000_000.0)
    assert fetched.data_sources.get("operating_cashflow") == "yahoo_financials_annual"

    refresh = refresh_sources_yahoo_cashflow_metrics(
        ticker="BLND.L",
        sources_dir=sources,
    )
    assert refresh["updated"] is True
    assert refresh["operating_cashflow"] == pytest.approx(309_000_000.0)
    stored = json.loads((sources / "financials_annual.json").read_text(encoding="utf-8"))
    assert stored["cashflow_metrics"]["operating_cashflow"] == pytest.approx(309_000_000.0)


def test_eng_20261115_04_ingest_supplement_fills_ocf_from_ifrs_annual_rows(
    tmp_path: Path, monkeypatch
):
    """Regression (eng-20261115-04): ingest path reads IFRS Yahoo rows already on financials_annual."""
    from value_investor.fetch import CompanyMetrics
    from value_investor.research.ingest import (
        supplement_company_metrics_cashflow as ingest_supplement,
    )

    monkeypatch.chdir(tmp_path)
    sources = tmp_path / "output" / "research" / "BLND.L" / "sources"
    sources.mkdir(parents=True)
    financials = {
        "ticker": "BLND.L",
        "cash_flow": {
            "2025": {
                "Free Cash Flow": 12_000_000.0,
                "Cash Flowsfromusedin Operating Activities Direct": 309_000_000.0,
            },
        },
        "cashflow_metrics": {},
    }
    (sources / "financials_annual.json").write_text(json.dumps(financials), encoding="utf-8")

    metrics = CompanyMetrics(ticker="BLND.L", operating_cashflow=None, free_cashflow=None)
    filled = ingest_supplement(metrics, output_dir=Path("output"), allow_live_fetch=False)
    assert filled == ["operating_cashflow", "free_cashflow"]
    assert metrics.operating_cashflow == pytest.approx(309_000_000.0)
    assert metrics.free_cashflow == pytest.approx(12_000_000.0)
    assert metrics.data_sources.get("operating_cashflow") == "yahoo_financials_annual"


def test_eng_20261115_04_ingest_supplement_uses_cashflow_metrics_without_cash_flow_block(
    tmp_path: Path, monkeypatch
):
    """Regression (eng-20261115-04): cached cashflow_metrics alone must not trigger a live Yahoo refetch."""
    from value_investor.fetch import CompanyMetrics
    from value_investor.research.ingest import (
        supplement_company_metrics_cashflow as ingest_supplement,
    )

    monkeypatch.chdir(tmp_path)
    sources = tmp_path / "output" / "research" / "MEGP.L" / "sources"
    sources.mkdir(parents=True)
    financials = {
        "ticker": "MEGP.L",
        "cashflow_metrics": {
            "operating_cashflow": 90_762_000.0,
            "free_cashflow": 25_153_000.0,
        },
    }
    (sources / "financials_annual.json").write_text(json.dumps(financials), encoding="utf-8")

    metrics = CompanyMetrics(ticker="MEGP.L", operating_cashflow=None, free_cashflow=None)
    with patch(
        "value_investor.research.ingest.fetch_annual_financials",
        side_effect=AssertionError("live Yahoo fetch should not run"),
    ):
        filled = ingest_supplement(metrics, output_dir=Path("output"), allow_live_fetch=True)
    assert filled == ["operating_cashflow", "free_cashflow"]
    assert metrics.operating_cashflow == pytest.approx(90_762_000.0)


def test_eng_20261125_05_apply_cashflow_fallback_reads_ifrs_rows_from_annual_json():
    """Regression (eng-20261125-05): annual JSON cash_flow rows must backfill OCF without live fetch."""
    from value_investor.research.ingest import (
        apply_cashflow_metrics_fallback,
        enrich_screening_snapshot_with_yahoo_quarterly,
    )

    financials = {
        "ticker": "MEGP.L",
        "cash_flow": {
            "2025": {
                "Free Cash Flow": 25_153_000.0,
                "Cash Flowsfromusedin Operating Activities Direct": 90_762_000.0,
            },
        },
        "cashflow_metrics": {},
    }
    metrics = {"operating_cashflow": None, "free_cashflow": None}
    filled = apply_cashflow_metrics_fallback(metrics, financials)
    assert filled == ["operating_cashflow", "free_cashflow"]
    assert metrics["operating_cashflow"] == pytest.approx(90_762_000.0)
    assert metrics["free_cashflow"] == pytest.approx(25_153_000.0)

    snapshot = {"ticker": "MEGP.L", "operating_cashflow": None, "free_cashflow": None}
    enriched = enrich_screening_snapshot_with_yahoo_quarterly(snapshot, financials)
    assert enriched["operating_cashflow"] == pytest.approx(90_762_000.0)
    assert enriched["cashflow_metrics"]["operating_cashflow"] == pytest.approx(90_762_000.0)


def test_eng_20261129_02_fetch_backfills_ocf_before_quality_models(tmp_path: Path, monkeypatch):
    """Regression (eng-20261129-02): CompanyMetrics OCF from financials_annual before model scoring."""
    from types import SimpleNamespace

    from value_investor import fetch as fetch_mod
    from value_investor.models.piotroski import PiotroskiFScoreModel

    monkeypatch.chdir(tmp_path)
    sources = tmp_path / "output" / "research" / "MEGP.L" / "sources"
    sources.mkdir(parents=True)
    financials = {
        "ticker": "MEGP.L",
        "cash_flow": {
            "2025": {
                "Operating Cash Flow": 90_762_000.0,
                "Free Cash Flow": 25_153_000.0,
            },
        },
        "cashflow_metrics": {},
    }
    (sources / "financials_annual.json").write_text(json.dumps(financials), encoding="utf-8")

    class DummyTicker:
        @property
        def info(self):
            return {
                "longName": "ME Group International plc",
                "marketCap": 2_000_000_000.0,
                "netIncomeToCommon": 56_572_000.0,
            }

        @property
        def fast_info(self):
            return SimpleNamespace(market_cap=2_000_000_000.0)

        @property
        def balance_sheet(self):
            return None

        @property
        def income_stmt(self):
            return None

        @property
        def cashflow(self):
            return None

        financials = pd.DataFrame()
        quarterly_financials = None

    assert getattr(fetch_mod.fetch_company_metrics, "_cashflow_fallback_installed", False)

    with patch.object(fetch_mod.yf, "Ticker", lambda _sym: DummyTicker()):
        metrics = fetch_mod.fetch_company_metrics("MEGP.L")

    assert metrics.operating_cashflow == pytest.approx(90_762_000.0)
    assert metrics.free_cashflow == pytest.approx(25_153_000.0)
    row = metrics.to_dict()
    row["net_income"] = 56_572_000.0
    result = PiotroskiFScoreModel().evaluate(row)
    components = (result.details or {}).get("components") or []
    assert any(
        c.get("name") == "positive operating cash flow" and c.get("passed") for c in components
    )


def test_eng_20261209_02_supplement_reconciles_yahoo_fcf_against_sec_companyfacts(
    tmp_path: Path,
):
    """FCF: yfinance TTM free_cashflow on metrics must reconcile to filed FY OCF/FCF."""
    from value_investor.research.sec_companyfacts import SOURCE_FILENAME

    sources = tmp_path / "research" / "FCF" / "sources"
    sources.mkdir(parents=True)
    financials = {
        "ticker": "FCF",
        "cash_flow": {
            "2025": {
                "Operating Cash Flow": 187_540_000.0,
                "Free Cash Flow": 171_451_000.0,
                "Capital Expenditure": -16_089_000.0,
            },
        },
        "quarterly_cashflow": {},
        "cashflow_metrics": {
            "free_cashflow_ttm": 143_414_000.0,
            "operating_cashflow_ttm": 158_234_000.0,
        },
    }
    (sources / "financials_annual.json").write_text(json.dumps(financials), encoding="utf-8")
    (sources / SOURCE_FILENAME).write_text(
        json.dumps(
            {
                "ticker": "FCF",
                "latest": {
                    "operating_cashflow": 187_540_000.0,
                    "free_cashflow": 171_451_000.0,
                    "fiscal_year_label": "2025",
                },
                "annual": [
                    {"operating_cashflow": 187_540_000.0, "free_cashflow": 171_451_000.0},
                    {"operating_cashflow": 129_463_000.0, "free_cashflow": 113_917_000.0},
                ],
            }
        ),
        encoding="utf-8",
    )

    metrics = CompanyMetrics(
        ticker="FCF",
        operating_cashflow=None,
        free_cashflow=143_414_000.0,
    )
    filled = supplement_company_metrics_cashflow(
        metrics,
        sources_dir=sources,
        allow_live_fetch=False,
    )

    assert "operating_cashflow" in filled
    assert "free_cashflow" in filled
    assert metrics.operating_cashflow == pytest.approx(187_540_000.0)
    assert metrics.free_cashflow == pytest.approx(171_451_000.0)
    assert metrics.data_sources["operating_cashflow"] == "yahoo_financials_annual"
    assert metrics.data_sources["free_cashflow"] == "yahoo_financials_annual"


def test_eng_20261209_02_fetch_backfills_consistent_fcf_from_financials_annual(
    tmp_path: Path, monkeypatch
):
    """Regression: fetch cashflow fallback replaces stale yfinance TTM FCF with annual FY rows."""
    from types import SimpleNamespace

    from value_investor import fetch as fetch_mod

    monkeypatch.chdir(tmp_path)
    sources = tmp_path / "output" / "research" / "FCF" / "sources"
    sources.mkdir(parents=True)
    financials = {
        "ticker": "FCF",
        "cash_flow": {
            "2025": {
                "Operating Cash Flow": 187_540_000.0,
                "Free Cash Flow": 171_451_000.0,
            },
        },
        "cashflow_metrics": {},
    }
    (sources / "financials_annual.json").write_text(json.dumps(financials), encoding="utf-8")
    refresh_sources_yahoo_cashflow_metrics(ticker="FCF", sources_dir=sources)

    class DummyTicker:
        @property
        def info(self):
            return {
                "longName": "FirstCash Holdings Inc",
                "marketCap": 5_000_000_000.0,
                "freeCashflow": 143_414_000.0,
            }

        @property
        def fast_info(self):
            return SimpleNamespace(market_cap=5_000_000_000.0)

        @property
        def balance_sheet(self):
            return None

        @property
        def income_stmt(self):
            return None

        @property
        def cashflow(self):
            return None

        financials = pd.DataFrame()
        quarterly_financials = None

    fetch_mod.fetch_company_metrics._cashflow_fallback_installed = False  # type: ignore[attr-defined]
    install_fetch_cashflow_fallback()

    with patch.object(fetch_mod.yf, "Ticker", lambda _sym: DummyTicker()):
        metrics = fetch_mod.fetch_company_metrics("FCF")

    assert metrics.operating_cashflow == pytest.approx(187_540_000.0)
    assert metrics.free_cashflow == pytest.approx(171_451_000.0)
    assert metrics.data_sources.get("free_cashflow") == "yahoo_financials_annual"


def test_eng_20261210_04_sync_company_metrics_cashflow_from_richest_financials_annual(
    tmp_path: Path, monkeypatch
):
    """Regression (eng-20261210-04): sync OCF/FCF from committed annual JSON when output mirror is thin."""
    monkeypatch.chdir(tmp_path)
    output_sources = tmp_path / "output" / "research" / "MEGP.L" / "sources"
    output_sources.mkdir(parents=True)
    (output_sources / "financials_annual.json").write_text(
        json.dumps(
            {
                "ticker": "MEGP.L",
                "cash_flow": {"2025": {"Free Cash Flow": 12_000_000.0}},
                "cashflow_metrics": {},
            }
        ),
        encoding="utf-8",
    )

    committed_sources = tmp_path / "docs" / "data" / "research" / "MEGP.L" / "sources"
    committed_sources.mkdir(parents=True)
    (committed_sources / "financials_annual.json").write_text(
        json.dumps(
            {
                "ticker": "MEGP.L",
                "cashflow_metrics": {
                    "operating_cashflow": 90_762_000.0,
                    "free_cashflow": 25_153_000.0,
                },
            }
        ),
        encoding="utf-8",
    )

    metrics = CompanyMetrics(
        ticker="MEGP.L",
        operating_cashflow=12_000_000.0,
        free_cashflow=12_000_000.0,
    )
    filled = supplement_company_metrics_cashflow(
        metrics,
        ticker="MEGP.L",
        output_dir=Path("output"),
        allow_live_fetch=False,
    )

    assert "operating_cashflow" in filled
    assert "free_cashflow" in filled
    assert metrics.operating_cashflow == pytest.approx(90_762_000.0)
    assert metrics.free_cashflow == pytest.approx(25_153_000.0)
    assert metrics.data_sources.get("operating_cashflow") == "yahoo_financials_annual"
    assert metrics.data_sources.get("free_cashflow") == "yahoo_financials_annual"


def test_eng_20261213_02_rejects_mismatched_ticker_financials_annual(tmp_path: Path, monkeypatch):
    """Regression (eng-20261213-02): do not backfill OCF from another ticker's financials_annual.json."""
    monkeypatch.chdir(tmp_path)
    sources = tmp_path / "output" / "research" / "MEGP.L" / "sources"
    sources.mkdir(parents=True)
    wrong = {
        "ticker": "OTHER.L",
        "cash_flow": {
            "2025": {
                "Operating Cash Flow": 999_000_000.0,
                "Free Cash Flow": 888_000_000.0,
            },
        },
    }
    (sources / "financials_annual.json").write_text(json.dumps(wrong), encoding="utf-8")

    metrics = CompanyMetrics(ticker="MEGP.L", operating_cashflow=None, free_cashflow=None)
    filled = supplement_company_metrics_cashflow(
        metrics,
        ticker="MEGP.L",
        output_dir=Path("output"),
        allow_live_fetch=False,
    )

    assert filled == []
    assert metrics.operating_cashflow is None
    assert metrics.free_cashflow is None


def test_eng_20261213_02_backfills_ocf_when_metric_nan(tmp_path: Path, monkeypatch):
    """Regression (eng-20261213-02): NaN OCF on CompanyMetrics still backfills from annual JSON."""
    import math

    monkeypatch.chdir(tmp_path)
    sources = tmp_path / "output" / "research" / "MEGP.L" / "sources"
    sources.mkdir(parents=True)
    financials = {
        "ticker": "MEGP.L",
        "cash_flow": {
            "2025": {
                "Operating Cash Flow": 90_762_000.0,
                "Free Cash Flow": 25_153_000.0,
            },
        },
    }
    (sources / "financials_annual.json").write_text(json.dumps(financials), encoding="utf-8")

    metrics = CompanyMetrics(
        ticker="MEGP.L",
        operating_cashflow=math.nan,
        free_cashflow=None,
    )
    filled = supplement_company_metrics_cashflow(
        metrics,
        ticker="MEGP.L",
        output_dir=Path("output"),
        allow_live_fetch=False,
    )

    assert "operating_cashflow" in filled
    assert "free_cashflow" in filled
    assert metrics.operating_cashflow == pytest.approx(90_762_000.0)
    assert metrics.free_cashflow == pytest.approx(25_153_000.0)


def test_fetch_annual_financials_includes_cashflow_metrics(monkeypatch):
    cashflow_df = pd.DataFrame(
        {"2024": [90_800_000.0, 55_000_000.0]},
        index=["Operating Cash Flow", "Free Cash Flow"],
    )
    quarterly_cashflow_df = pd.DataFrame(
        {
            pd.Timestamp("2025-09-30"): [29_728_000_000.0, -3_242_000_000.0, 26_486_000_000.0],
            pd.Timestamp("2025-06-30"): [53_925_000_000.0, -2_373_000_000.0, 51_552_000_000.0],
            pd.Timestamp("2025-03-31"): [28_702_000_000.0, -1_971_000_000.0, 26_731_000_000.0],
            pd.Timestamp("2024-12-31"): [34_369_000_000.0, -2_455_000_000.0, 31_914_000_000.0],
        },
        index=["Operating Cash Flow", "Capital Expenditure", "Free Cash Flow"],
    )

    class DummyTicker:
        financials = pd.DataFrame()
        balance_sheet = pd.DataFrame()
        cashflow = cashflow_df
        quarterly_financials = None
        quarterly_cashflow = quarterly_cashflow_df

    monkeypatch.setattr("value_investor.research.ingest.yf.Ticker", lambda _t: DummyTicker())
    payload = fetch_annual_financials("MEGP.L")
    assert payload["cashflow_metrics"]["operating_cashflow"] == 90_800_000.0
    assert payload["cashflow_metrics"]["free_cashflow"] == 55_000_000.0
    assert payload["quarterly_cashflow"]["2025-09-30"]["Operating Cash Flow"] == 29_728_000_000.0
    assert payload["cashflow_metrics"]["free_cashflow_ttm"] == pytest.approx(136_683_000_000.0)


def test_headline_relevant_to_issuer_filters_noise():
    assert headline_relevant_to_issuer(
        "Morgan Sindall Full Year Results", "Morgan Sindall Group plc", "MGNS.L"
    )
    assert headline_relevant_to_issuer("MGNS Interim Results", "Morgan Sindall Group plc", "MGNS.L")
    assert headline_relevant_to_issuer(
        "ME Group Full Year Results", "ME Group International plc", "MEGP.L"
    )
    assert headline_relevant_to_issuer(
        "MEGP Interim Results", "ME Group International plc", "MEGP.L"
    )
    assert not headline_relevant_to_issuer(
        "Abri Group / SEGRO trading update", "Morgan Sindall Group plc", "MGNS.L"
    )
    assert not headline_relevant_to_issuer(
        "Form 8.3 - Rotork plc", "Hikma Pharmaceuticals PLC", "HIK.L"
    )
    assert not headline_relevant_to_issuer("Net Asset Value(s)", "AEP Plantations Plc", "AEP.L")
    assert not headline_relevant_to_issuer(
        "Development Partnership for 294-unit hotel - Investegate",
        "ME Group International plc",
        "MEGP.L",
    )
    assert headline_relevant_to_issuer(
        "Harbour Energy trading update", "Harbour Energy plc", "HBR.L"
    )
    assert not headline_relevant_to_issuer(
        "Form 38.5b (EPT/NON-RI) - DCC Energy plc Amend",
        "Harbour Energy plc",
        "HBR.L",
    )


def test_filter_misattributed_filings_drops_hbr_dcc_energy_ticker_rns_collateral():
    """eng-20261107-04: HBR.L ticker_rns global feed must not keep DCC Energy EPT rows."""
    row = {
        "id": "e245e5e4ca8522a8",
        "source": "ticker_rns_api",
        "headline": "Form 38.5b (EPT/NON-RI) - DCC Energy plc Amend",
        "has_body": True,
    }
    kept = filter_misattributed_filings(
        [row],
        company_name="Harbour Energy plc",
        ticker="HBR.L",
        regime="uk_rns",
    )
    assert kept == []


def test_fetch_filings_ticker_api_drops_unrelated_global_feed(monkeypatch):
    payload = {
        "data": [
            {"headline": "Form 8.3 - Rotork plc", "timestamp": "2026-07-22T10:00:00Z"},
            {
                "headline": "Hikma Pharmaceuticals Full Year Results",
                "timestamp": "2026-03-01T07:00:00Z",
                "url": "https://example.com/hikma-fy.html",
            },
        ],
        "warnings": ["The 'symbol' filter is not available on your plan and was ignored."],
    }
    monkeypatch.setattr(
        "value_investor.research.filings._http_get",
        lambda url, headers=None, timeout=60: json.dumps(payload).encode("utf-8"),
    )
    monkeypatch.setenv("TICKER_API_KEY", "test-key")
    from value_investor.research.filings import fetch_filings_ticker_api

    rows = fetch_filings_ticker_api(
        ticker="HIK.L",
        company_name="Hikma Pharmaceuticals PLC",
    )
    assert len(rows) == 1
    assert "Hikma" in rows[0]["headline"]


def test_fetch_filing_body_parses_sec_inline_xbrl(monkeypatch):
    html = """
    <html><body>
    <ix:header><ix:hidden>us-gaap:RevenueMember 2025-01-01 0000863064</ix:hidden></ix:header>
    <ix:hidden>rio:RioTintoLimitedMember iso4217:USD xbrli:shares</ix:hidden>
    <div>Cover page checkbox ITEM 1. Legal Proceedings noise</div>
    <div>CONSOLIDATED INCOME STATEMENT</div>
    <p>Revenue increased to $57.6 billion in 2025 driven by copper and aluminium.</p>
    <p>Underlying EBITDA was $25.4 billion and net debt increased after acquisitions.</p>
    <p>Operating cash flow remained strong while capital expenditure rose on growth projects.</p>
    </body></html>
    """
    monkeypatch.setattr(
        "value_investor.research.filings._http_get",
        lambda url, headers=None, timeout=60: html.encode("utf-8"),
    )
    text = fetch_filing_body("https://www.sec.gov/Archives/edgar/data/863064/x/rio-20251231.htm")
    assert text is not None
    assert "CONSOLIDATED INCOME STATEMENT" in text
    assert "Revenue increased" in text
    assert "us-gaap:RevenueMember" not in text
    assert "RioTintoLimitedMember" not in text


def test_fetch_filing_body_resolves_sec_pdf_wrapper(monkeypatch):
    """Regression: HLN.L 6-K indexed as -pdf.htm must follow the linked exhibit PDF."""
    cover_html = """
    <html><body>
    <div>FORM 6-K REPORT OF FOREIGN PRIVATE ISSUER</div>
    <p>Haleon plc Commission File Number: 001-41411</p>
    <a href="a2418q.pdf">Exhibit 99.1</a>
    </body></html>
    """
    pdf_text = (
        "Haleon plc: Cash tender offer for outstanding 2027 3.375% Fixed Rate Notes. "
        "London, 11 August 2026: Haleon plc announces a cash tender offer for "
        "$1,999 million of outstanding senior notes due March 2027. Bondholders will "
        "receive a price equal to the tender offer consideration plus accrued interest. "
        "The tender offer expires on 8 September 2026 unless extended. "
        "Full results of the tender offer will be announced after the expiration date."
    )

    def fake_http_get(url, headers=None, timeout=60):
        if url.endswith("a2418q-pdf.htm"):
            return cover_html.encode("utf-8")
        if url.endswith("a2418q.pdf"):
            return pdf_text.encode("utf-8")
        raise AssertionError(f"unexpected url: {url}")

    monkeypatch.setattr("value_investor.research.filings._http_get", fake_http_get)
    monkeypatch.setattr(
        "value_investor.research.filings._extract_filing_document_text",
        lambda raw, content_type: raw.decode("utf-8"),
    )
    url = "https://www.sec.gov/Archives/edgar/data/1900304/000165495426007463/a2418q-pdf.htm"
    text = fetch_filing_body(url)
    assert text is not None
    assert "Cash tender offer" in text
    assert "2027 3.375%" in text


def test_sec_href_to_archive_url_resolves_site_root_and_ix_viewer():
    base = "https://www.sec.gov/Archives/edgar/data/1075124/000119312526338256"
    assert (
        _sec_href_to_archive_url(
            "/Archives/edgar/data/1075124/000119312526338256/tri-ex99_1.htm",
            base=base,
        )
        == f"{base}/tri-ex99_1.htm"
    )
    assert (
        _sec_href_to_archive_url(
            "/ix?doc=/Archives/edgar/data/1075124/000119312526338256/tri-ex99_2.htm",
            base=base,
        )
        == f"{base}/tri-ex99_2.htm"
    )
    assert _sec_href_to_archive_url("tri-ex99_3.htm", base=base) == f"{base}/tri-ex99_3.htm"
    assert _sec_href_to_archive_url("/edgar/searchedgar/companysearch.html", base=base) is None


def test_fetch_filing_body_follows_sec_archive_root_exhibit_hrefs(monkeypatch):
    """TRI/SU/NTR 6-K leftover IWB: EDGAR indexes use /Archives/ hrefs, not relative files."""
    cover_html = """
    <html><body>
    <div>FORM 6-K REPORT OF FOREIGN PRIVATE ISSUER</div>
    <p>Thomson Reuters Corporation Commission File Number: 1-31349</p>
    <p>Exhibit 99.1 Management's Discussion and Analysis is attached.</p>
    </body></html>
    """
    index_html = """
    <html><body>
    <a href="/Archives/edgar/data/1075124/000119312526338256/tri-20260630.htm">6-K</a>
    <a href="/Archives/edgar/data/1075124/000119312526338256/tri-ex99_1.htm">EX-99.1</a>
    <a href="/ix?doc=/Archives/edgar/data/1075124/000119312526338256/tri-ex99_2.htm">EX-99.2</a>
    </body></html>
    """
    mda = (
        "Thomson Reuters Second Quarter Report 2026 Management's Discussion and Analysis. "
        "Revenue increased and operating profit rose. Adjusted EBITDA and free cash flow "
        "were $1.2 billion. Net debt declined. Going concern and pension notes follow. "
        "Results for the six months ended June 30, 2026. "
    ) * 20

    def fake_http_get(url, headers=None, timeout=60):
        if url.endswith("tri-20260630.htm"):
            return cover_html.encode("utf-8")
        if url.endswith("0001193125-26-338256-index.htm"):
            return index_html.encode("utf-8")
        if url.endswith("tri-ex99_1.htm"):
            return f"<html><body>{mda}</body></html>".encode()
        raise AssertionError(f"unexpected url: {url}")

    monkeypatch.setattr("value_investor.research.filings._http_get", fake_http_get)
    text = fetch_filing_body(
        "https://www.sec.gov/Archives/edgar/data/1075124/000119312526338256/tri-20260630.htm"
    )
    assert text is not None
    assert "Management's Discussion" in text
    assert "free cash flow" in text


def test_fetch_filing_body_skips_non_financial_sec_exhibits(monkeypatch):
    """Code-of-conduct / dividend stubs must not fill leftover 6-K indexed-without-body rows."""
    cover_html = "<html><body><div>FORM 6-K</div><p>Exhibit 99.1 attached.</p></body></html>"
    index_html = """
    <html><body>
    <a href="/Archives/edgar/data/311337/000110465925025404/tm259647d1_6k.htm">6-K</a>
    <a href="/Archives/edgar/data/311337/000110465925025404/tm259647d1_ex99-1.htm">EX-99.1</a>
    </body></html>
    """
    policy = "POLICY STATEMENT BUSINESS CONDUCT Number CO-PS03 Document Owner CEO. " * 80

    def fake_http_get(url, headers=None, timeout=60):
        if url.endswith("tm259647d1_6k.htm"):
            return cover_html.encode("utf-8")
        if url.endswith("0001104659-25-025404-index.htm"):
            return index_html.encode("utf-8")
        if url.endswith("tm259647d1_ex99-1.htm"):
            return f"<html><body>{policy}</body></html>".encode()
        raise AssertionError(f"unexpected url: {url}")

    monkeypatch.setattr("value_investor.research.filings._http_get", fake_http_get)
    assert (
        fetch_filing_body(
            "https://www.sec.gov/Archives/edgar/data/311337/000110465925025404/tm259647d1_6k.htm"
        )
        is None
    )


def test_refetch_residual_filing_bodies_fetches_sec_pdf_wrapper(tmp_path, monkeypatch):
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    sec_url = "https://www.sec.gov/Archives/edgar/data/1900304/000165495426007463/a2418q-pdf.htm"
    index = {
        "ticker": "HLN.L",
        "company_name": "Haleon plc",
        "filings": [
            {
                "id": "209e954fb6528f31",
                "source": "sec_edgar",
                "headline": "6-K: CASH TENDER OFFER FOR OUTSTANDING 2027 3.375% FIXED RATE NOTES",
                "published_at": "2026-08-11T00:00:00+00:00",
                "url": sec_url,
                "period": "interim",
                "has_body": False,
                "body_path": None,
                "priority": 80,
            }
        ],
    }
    (filings_dir / "filings_index.json").write_text(json.dumps(index), encoding="utf-8")
    monkeypatch.setattr(
        "value_investor.research.filings.enrich_filing_rows",
        lambda filings, **kwargs: list(filings),
    )
    pdf_text = (
        "Haleon plc: Cash tender offer for outstanding 2027 3.375% Fixed Rate Notes. "
        "London, 11 August 2026: Haleon plc announces a cash tender offer for "
        "$1,999 million of outstanding senior notes due March 2027. Bondholders will "
        "receive a price equal to the tender offer consideration plus accrued interest. "
        "The tender offer expires on 8 September 2026 unless extended. "
        "Full results of the tender offer will be announced after the expiration date."
    )

    def fake_http_get(url, headers=None, timeout=60):
        if url.endswith("a2418q-pdf.htm"):
            return (
                b"<html><body><div>FORM 6-K</div>"
                b'<a href="a2418q.pdf">Exhibit 99.1</a></body></html>'
            )
        if url.endswith("a2418q.pdf"):
            return pdf_text.encode("utf-8")
        raise AssertionError(f"unexpected url: {url}")

    monkeypatch.setattr("value_investor.research.filings._http_get", fake_http_get)
    monkeypatch.setattr(
        "value_investor.research.filings._extract_filing_document_text",
        lambda raw, content_type: raw.decode("utf-8"),
    )
    result = refetch_residual_filing_bodies(
        filings_dir,
        ticker="HLN.L",
        company_name="Haleon plc",
        max_bodies=4,
    )
    assert result["attempted"] == 1
    assert result["fetched"] == 1
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    assert saved["filings"][0]["has_body"] is True


def test_extract_ixbrl_html_text_prefers_statutory_sections():
    html = """
    <html><body>
    <ix:hidden>ifrs-full:RevenueMember 2025-01-01</ix:hidden>
    <div>Cover noise</div>
    <div>STRATEGIC REPORT</div>
    <p>Revenue increased to £1.2 billion and operating profit rose 8%.</p>
    <p>Going concern: the directors have a reasonable expectation the group can meet its liabilities.</p>
    <p>Pension deficit reduced following triennial review and covenant headroom remains adequate.</p>
    </body></html>
    """
    text = _extract_ixbrl_html_text(html)
    assert "STRATEGIC REPORT" in text
    assert "Going concern" in text
    assert "ifrs-full:RevenueMember" not in text
    assert _filing_text_is_substantive(text)


def test_extract_investegate_html_text_keeps_results_narrative():
    html = """
    <html><body>
    <h1>ITV plc Full Year Results 2025</h1>
    <div>Summary by AI BETA Close X Short AI blurb only.</div>
    <p>Total external revenue increased 1% to £3,511 million and adjusted EBITA was £534 million.</p>
    <p>The proposed dividend is 5.0p per share, approximately £190 million in total.</p>
    <div>Related announcements</div>
  </body></html>
    """
    text = _extract_investegate_html_text(html)
    assert "£3,511 million" in text
    assert "dividend" in text.lower()
    assert "Related announcements" not in text


def test_fetch_filings_investegate_company_parses_company_page(monkeypatch):
    html = """
    <table>
      <tr>
        <td>05 Mar 2026</td><td>07:00 AM</td>
        <td><a href="https://www.investegate.co.uk/announcement/rns/itv--itv/itv-plc-full-year-results-2025/9459201">ITV plc Full Year Results 2025</a></td>
      </tr>
    </table>
    """
    monkeypatch.setattr(
        "value_investor.research.filings._http_get",
        lambda url, headers=None, timeout=60: html.encode("utf-8"),
    )
    rows = fetch_filings_investegate_company(ticker="ITV.L", company_name="ITV plc")
    assert len(rows) == 1
    assert rows[0]["source"] == "investegate_direct"
    assert rows[0]["period"] == "annual"
    assert "investegate.co.uk/announcement/" in rows[0]["url"]


def test_fetch_filings_investegate_company_amc_l_parses_announcement_link_rows(monkeypatch):
    """eng-20261220-05: AMC.L company page uses announcement-link anchors (Airtel Mobile Commerce)."""
    html = """
    <table><tbody>
      <tr>
        <td>26 Oct 2026</td><td>07:00 AM</td>
        <td><div class="text-center"><a class="regulatory source-RNS" href="#">RNS</a></div></td>
        <td>
          <a class="announcement-link" href="https://www.investegate.co.uk/announcement/rns/airtel-mobile-commerce-n-v---amc/half-year-financial-results/9839984">Half-year Financial Results</a>
        </td>
      </tr>
    </tbody></table>
    """
    monkeypatch.setattr(
        "value_investor.research.filings._http_get",
        lambda url, headers=None, timeout=60: html.encode("utf-8"),
    )
    rows = fetch_filings_investegate_company(
        ticker="AMC.L",
        company_name="Airtel Mobile Commerce N.V.",
    )
    assert len(rows) == 1
    assert rows[0]["period"] == "interim"
    assert "airtel-mobile-commerce-n-v---amc" in rows[0]["url"]


def test_fetch_filings_investegate_company_amc_l_rejects_amur_minerals_slug(monkeypatch):
    """eng-20261220-05: EPIC AMC must not keep prior Amur Minerals RNS rows."""
    html = """
    <table>
      <tr>
        <td>18 Nov 2024</td><td>07:00 AM</td>
        <td><a href="https://www.investegate.co.uk/announcement/rns/amur-minerals-corporation-npv--amc/interim-results-2023-/7773853">Interim Results 2023</a></td>
      </tr>
    </table>
    """

    monkeypatch.setattr(
        "value_investor.research.filings._http_get",
        lambda url, headers=None, timeout=60: html.encode("utf-8"),
    )
    rows = fetch_filings_investegate_company(
        ticker="AMC.L",
        company_name="Airtel Mobile Commerce N.V.",
    )
    assert rows == []


def test_fetch_filings_investegate_company_keeps_bare_rns_headlines(monkeypatch):
    """Issuer company pages list titles without repeating the EPIC or brand name."""
    html = """
    <table>
      <tr>
        <td>13 Jul 2026</td><td>07:00 AM</td>
        <td><a href="https://www.investegate.co.uk/announcement/rns/grafton-group-ut-cdi---gftu/trading-update/1">Trading Update</a></td>
      </tr>
      <tr>
        <td>05 Mar 2026</td><td>07:00 AM</td>
        <td><a href="https://www.investegate.co.uk/announcement/rns/grafton-group-ut-cdi---gftu/final-results/2">Final Results</a></td>
      </tr>
    </table>
    """
    monkeypatch.setattr(
        "value_investor.research.filings._http_get",
        lambda url, headers=None, timeout=60: html.encode("utf-8"),
    )
    rows = fetch_filings_investegate_company(
        ticker="GFTU.L",
        company_name="Grafton Group plc",
    )
    assert len(rows) == 2
    periods = {row["period"] for row in rows}
    assert "trading_update" in periods
    assert "annual" in periods


def test_headline_relevant_to_issuer_gftu_gn5_alias():
    assert headline_relevant_to_issuer(
        "Grafton Group plc (GN5) Trading Update",
        "Grafton Group plc",
        "GFTU.L",
    )
    assert headline_relevant_to_issuer(
        "Grafton Group Full Year Results",
        "Grafton Group plc",
        "GFTU.L",
    )


def test_fetch_filings_ticker_api_tries_gn5_alias_when_gftu_empty(monkeypatch):
    calls: list[str] = []

    def fake_get(url, headers=None, timeout=60):
        if "symbol=GFTU" in url:
            return json.dumps({"data": []}).encode("utf-8")
        if "symbol=GN5" in url:
            calls.append("GN5")
            return json.dumps(
                {
                    "data": [
                        {
                            "headline": "Grafton Group plc Interim Results",
                            "symbol": "GN5",
                            "timestamp": "2026-07-01T07:00:00Z",
                            "url": "https://newswire.tickerapp.net/rns/2026-07-01/gn5/interim.pdf",
                        },
                    ],
                }
            ).encode("utf-8")
        raise AssertionError(url)

    monkeypatch.setattr("value_investor.research.filings._http_get", fake_get)
    monkeypatch.setenv("TICKER_API_KEY", "test-key")
    from value_investor.research.filings import fetch_filings_ticker_api

    rows = fetch_filings_ticker_api(
        ticker="GFTU.L",
        company_name="Grafton Group plc",
    )
    assert calls == ["GN5"]
    assert len(rows) == 1
    assert rows[0]["period"] == "interim"


def test_filter_misattributed_news_articles_drops_sector_noise():
    from value_investor.research.ingest import filter_misattributed_news_articles

    articles = [
        {
            "id": "good",
            "title": "Grafton Group plc Trading Update",
        },
        {
            "id": "bad",
            "title": "Breedon Reports Higher Revenue and Raises Dividend",
        },
    ]
    kept = filter_misattributed_news_articles(
        articles,
        company_name="Grafton Group plc",
        ticker="GFTU.L",
        market="ftse350",
    )
    assert [row["id"] for row in kept] == ["good"]


def test_enrich_filing_rows_resolves_google_wrapper(monkeypatch):
    google_row = {
        "id": "g1",
        "source": "google_news_investegate",
        "headline": "ITV plc Full Year Results 2025 - Investegate",
        "published_at": "2026-03-05T00:00:00+00:00",
        "url": "https://news.google.com/rss/articles/abc",
        "period": "annual",
        "has_body": False,
        "priority": 100,
    }
    monkeypatch.setattr(
        "value_investor.research.filings.fetch_filings_investegate_company",
        lambda **kwargs: [
            {
                "id": "i1",
                "source": "investegate_direct",
                "headline": "ITV plc Full Year Results 2025",
                "published_at": "2026-03-05T00:00:00+00:00",
                "url": "https://www.investegate.co.uk/announcement/rns/itv--itv/itv-plc-full-year-results-2025/9459201",
                "period": "annual",
                "has_body": False,
                "priority": 125,
            }
        ],
    )
    enriched = enrich_filing_rows(
        [google_row],
        ticker="ITV.L",
        company_name="ITV plc",
    )
    assert enriched[0]["source"] == "investegate_resolved"
    resolved_url = enriched[0]["url"]
    assert "news.google.com" not in resolved_url
    assert (
        "investegate.co.uk/announcement/" in resolved_url
        or "londonstockexchange.com" in resolved_url
    )
    assert enriched[0]["period"] == "annual"


def test_enrich_filing_rows_reclassifies_trading_update(monkeypatch):
    google_row = {
        "id": "g2",
        "source": "google_news_investegate",
        "headline": "ITV plc Q1 Trading Update - Investegate",
        "published_at": "2026-05-14T00:00:00+00:00",
        "url": "https://news.google.com/rss/articles/q1",
        "period": "other",
        "has_body": False,
        "priority": 50,
    }
    monkeypatch.setattr(
        "value_investor.research.filings.fetch_filings_investegate_company",
        lambda **kwargs: [
            {
                "id": "i2",
                "source": "investegate_direct",
                "headline": "ITV plc Q1 Trading Update",
                "published_at": "2026-05-14T00:00:00+00:00",
                "url": "https://www.investegate.co.uk/announcement/rns/itv--itv/q1-trading/1",
                "period": "interim",
                "has_body": False,
                "priority": 90,
            }
        ],
    )
    enriched = enrich_filing_rows(
        [google_row],
        ticker="ITV.L",
        company_name="ITV plc",
    )
    assert enriched[0]["period"] == "trading_update"
    assert enriched[0]["priority"] >= 60


def test_enrich_filing_rows_decodes_google_news_to_lse_direct(monkeypatch):
    """eng-20260915-01: indexed Google News URLs must rewrite to direct LSE fetch links."""
    google_row = {
        "id": "g_lse",
        "source": "google_news_investegate",
        "headline": "ITV plc Full Year Results 2025 - Investegate",
        "published_at": "2026-03-05T00:00:00+00:00",
        "url": "https://news.google.com/rss/articles/CBMiabc?oc=5",
        "period": "annual",
        "has_body": False,
        "priority": 100,
    }
    lse_html = "https://docs.londonstockexchange.com/rns/itv/fy2025.html"
    monkeypatch.setattr(
        "value_investor.research.filings.fetch_filings_investegate_company",
        lambda **kwargs: [],
    )
    monkeypatch.setattr(
        "value_investor.research.filings.resolve_google_news_publisher_url",
        lambda url: lse_html if "news.google.com" in url else url,
    )
    enriched = enrich_filing_rows(
        [google_row],
        ticker="ITV.L",
        company_name="ITV plc",
    )
    assert enriched[0]["url"] == lse_html
    assert enriched[0]["source"] == "investegate_resolved"


def test_enrich_filing_rows_upgrades_investegate_html_to_lse_pdf(monkeypatch):
    """eng-20260915-01: Investegate announcement pages upgrade to LSE PDF on enrich."""
    ig_url = "https://www.investegate.co.uk/announcement/rns/itv--itv/fy/1"
    lse_pdf = "https://www.londonstockexchange.com/rns-attachment/pdf/abc/itv-fy2025.pdf"
    row = {
        "id": "ig_fy",
        "source": "investegate_resolved",
        "headline": "ITV plc Full Year Results 2025",
        "published_at": "2026-03-05T00:00:00+00:00",
        "url": ig_url,
        "period": "annual",
        "has_body": False,
        "priority": 120,
    }
    monkeypatch.setattr(
        "value_investor.research.filings.fetch_filings_investegate_company",
        lambda **kwargs: [],
    )
    monkeypatch.setattr(
        "value_investor.research.filings.resolve_investegate_lse_pdf_url",
        lambda url: lse_pdf if url == ig_url else None,
    )
    enriched = enrich_filing_rows(
        [row],
        ticker="ITV.L",
        company_name="ITV plc",
    )
    assert enriched[0]["url"] == lse_pdf


def test_resolve_investegate_document_url_finds_lse_pdf():
    html = """
    <p>Click on or paste the following link into your web browser to view the associated PDF document.
    <a href="http://www.rns-pdf.londonstockexchange.com/rns/3965V_1-2026-3-4.pdf">PDF</a></p>
    """
    assert resolve_investegate_document_url(html) == (
        "http://www.rns-pdf.londonstockexchange.com/rns/3965V_1-2026-3-4.pdf"
    )


def test_resolve_investegate_lse_pdf_url_upgrades_investegate_page(monkeypatch):
    investegate_url = "https://www.investegate.co.uk/announcement/rns/itv--itv/itv-plc-full-year-results-2025/9459201"
    lse_pdf = "http://www.rns-pdf.londonstockexchange.com/rns/3965V_1-2026-3-4.pdf"
    html = f'<a href="{lse_pdf}">PDF</a>'
    monkeypatch.setattr(
        "value_investor.research.filings._http_get",
        lambda url, headers=None, timeout=60: html.encode("utf-8"),
    )
    assert resolve_investegate_lse_pdf_url(investegate_url) == lse_pdf
    assert resolve_investegate_lse_pdf_url(lse_pdf) == lse_pdf


def test_resolve_lse_document_url_finds_embedded_pdf():
    lse_pdf = "http://www.rns-pdf.londonstockexchange.com/rns/3965V_1-2026-3-4.pdf"
    html = f"""
    <html><body>
    <p>View the associated PDF document.</p>
    <a href="{lse_pdf}">PDF</a>
    </body></html>
    """
    assert resolve_lse_document_url(html) == lse_pdf


def test_resolve_lse_rns_document_url_upgrades_html_wrapper(monkeypatch):
    lse_html = "https://docs.londonstockexchange.com/rns/abc123/announcement.html"
    lse_pdf = "http://www.rns-pdf.londonstockexchange.com/rns/3965V_1-2026-3-4.pdf"
    page_html = f'<a href="{lse_pdf}">Download PDF</a>'

    def fake_get(url, headers=None, timeout=60):
        if url == lse_html:
            return page_html.encode("utf-8")
        raise AssertionError(url)

    monkeypatch.setattr("value_investor.research.filings._http_get", fake_get)
    assert resolve_lse_rns_document_url(lse_html) == lse_pdf
    assert resolve_lse_rns_document_url(lse_pdf) == lse_pdf


def test_fetch_filing_body_lse_html_wrapper_follows_pdf(monkeypatch):
    lse_html = "https://docs.londonstockexchange.com/rns/abc123/announcement.html"
    lse_pdf = "http://www.rns-pdf.londonstockexchange.com/rns/3965V_1-2026-3-4.pdf"
    page_html = f'<a href="{lse_pdf}">Download PDF</a>'
    pdf_text = "A" * 250 + " revenue increased and operating profit rose sharply."

    def fake_get(url, headers=None, timeout=60):
        if url == lse_html:
            return page_html.encode("utf-8")
        if url == lse_pdf:
            return b"%PDF-fake"
        raise AssertionError(f"unexpected url {url}")

    monkeypatch.setattr("value_investor.research.filings._http_get", fake_get)
    monkeypatch.setattr(
        "value_investor.research.filings._extract_filing_document_text",
        lambda raw, content_type: pdf_text,
    )
    text = fetch_filing_body(lse_html)
    assert text is not None
    assert "revenue increased" in text


def test_fetch_filings_investegate_company_tries_gn5_alias_for_gftu(monkeypatch):
    html = """
    <table>
      <tr>
        <td>05 Mar 2026</td><td>07:00 AM</td>
        <td><a href="https://www.investegate.co.uk/announcement/rns/grafton-group-ut-cdi---gftu/final-results/2">Final Results</a></td>
      </tr>
    </table>
    """

    def fake_get(url, headers=None, timeout=60):
        if "/company/GFTU" in url:
            return b"<html></html>"
        if "/company/GN5" in url:
            return html.encode("utf-8")
        raise AssertionError(url)

    monkeypatch.setattr("value_investor.research.filings._http_get", fake_get)
    rows = fetch_filings_investegate_company(
        ticker="GFTU.L",
        company_name="Grafton Group plc",
    )
    assert len(rows) == 1
    assert rows[0]["period"] == "annual"


def test_fetch_filing_body_investegate_follows_lse_pdf(monkeypatch):
    investegate_url = "https://www.investegate.co.uk/announcement/rns/itv--itv/itv-plc-full-year-results-2025/9459201"
    lse_pdf = "http://www.rns-pdf.londonstockexchange.com/rns/3965V_1-2026-3-4.pdf"
    investegate_html = f"""
    <h1>ITV plc Full Year Results 2025</h1>
    <p>Short blurb only.</p>
    <a href="{lse_pdf}">PDF</a>
    """
    pdf_text = "A" * 250 + " revenue increased and operating profit rose sharply."

    def fake_get(url, headers=None, timeout=60):
        if url == investegate_url:
            return investegate_html.encode("utf-8")
        if url == lse_pdf:
            return b"%PDF-fake"
        raise AssertionError(f"unexpected url {url}")

    monkeypatch.setattr("value_investor.research.filings._http_get", fake_get)
    monkeypatch.setattr(
        "value_investor.research.filings._extract_filing_document_text",
        lambda raw, content_type: pdf_text,
    )
    text = fetch_filing_body(investegate_url)
    assert text is not None
    assert "revenue increased" in text


def test_resolve_investegate_document_url_follows_gsk_annual_report_microsite(monkeypatch):
    """GSK stub RNS pages link to annualreport.gsk.com instead of an LSE PDF."""
    investegate_html = """
    <h1>GSK publishes Annual Report 2025</h1>
    <p>Available on the company website.</p>
    <a href="https://annualreport.gsk.com">Annual Report 2025</a>
    """
    microsite_html = """
    <a href="/media/kn0bknmd/annual-report-2025.pdf">Annual Report 2025</a>
    <a href="/media/immdjzop/financial-statements-2025.pdf">Financial statements</a>
    """

    def fake_get(url, headers=None, timeout=60):
        if url == "https://annualreport.gsk.com":
            return microsite_html.encode("utf-8")
        raise AssertionError(f"unexpected url {url}")

    monkeypatch.setattr("value_investor.research.filings._http_get", fake_get)
    assert resolve_investegate_document_url(investegate_html) == (
        "https://www.gsk.com/media/kn0bknmd/annual-report-2025.pdf"
    )


def test_fetch_filing_body_investegate_follows_gsk_annual_report_microsite(monkeypatch):
    investegate_url = (
        "https://www.investegate.co.uk/announcement/rns/gsk--gsk/"
        "gsk-publishes-annual-report-2025/9460267"
    )
    microsite_url = "https://annualreport.gsk.com"
    gsk_pdf = "https://www.gsk.com/media/kn0bknmd/annual-report-2025.pdf"
    investegate_html = f"""
    <h1>GSK publishes Annual Report 2025</h1>
    <p>Available on the company website.</p>
    <a href="{microsite_url}">Annual Report 2025</a>
    """
    microsite_html = '<a href="/media/kn0bknmd/annual-report-2025.pdf">Annual Report</a>'
    pdf_text = "Annual report narrative " + ("revenue increased " * 40)

    def fake_get(url, headers=None, timeout=60):
        if url == investegate_url:
            return investegate_html.encode("utf-8")
        if url == microsite_url:
            return microsite_html.encode("utf-8")
        if url == gsk_pdf:
            return b"%PDF-fake"
        raise AssertionError(f"unexpected url {url}")

    monkeypatch.setattr("value_investor.research.filings._http_get", fake_get)
    monkeypatch.setattr(
        "value_investor.research.filings._extract_filing_document_text",
        lambda raw, content_type: pdf_text,
    )
    text = fetch_filing_body(investegate_url)
    assert text is not None
    assert "Annual report narrative" in text


def test_refetch_investegate_filing_bodies_gsk_annual_report_stub(tmp_path, monkeypatch):
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    investegate_url = (
        "https://www.investegate.co.uk/announcement/rns/gsk--gsk/"
        "gsk-publishes-annual-report-2025/9460267"
    )
    index = {
        "ticker": "GSK.L",
        "company_name": "GSK plc",
        "filings": [
            {
                "id": "db941b0e4174a2a7",
                "source": "investegate_resolved",
                "headline": "GSK publishes Annual Report 2025 - Investegate",
                "published_at": "2026-03-05T10:02:32+00:00",
                "url": investegate_url,
                "period": "annual",
                "has_body": False,
                "body_path": None,
                "priority": 120,
            }
        ],
    }
    (filings_dir / "filings_index.json").write_text(json.dumps(index), encoding="utf-8")
    monkeypatch.setattr(
        "value_investor.research.filings.enrich_filing_rows",
        lambda rows, *, ticker, company_name: list(rows),
    )
    monkeypatch.setattr(
        "value_investor.research.filings.fetch_filing_body",
        lambda url: "Annual report narrative " + ("revenue increased " * 40),
    )
    result = refetch_investegate_filing_bodies(
        filings_dir,
        ticker="GSK.L",
        company_name="GSK plc",
        max_bodies=5,
    )
    assert result["attempted"] == 1
    assert result["fetched"] == 1
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    assert saved["filings"][0]["has_body"] is True
    assert (filings_dir / "bodies" / "db941b0e4174a2a7.txt").exists()


def test_refetch_investegate_filing_bodies_resolves_and_downloads(tmp_path, monkeypatch):
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    index = {
        "ticker": "ITV.L",
        "company_name": "ITV plc",
        "filings": [
            {
                "id": "gnews1",
                "source": "google_news_investegate",
                "headline": "ITV plc Full Year Results 2025 - Investegate",
                "published_at": "2026-03-05T00:00:00+00:00",
                "url": "https://news.google.com/rss/articles/abc",
                "period": "other",
                "has_body": False,
                "body_path": None,
                "priority": 50,
            }
        ],
    }
    (filings_dir / "filings_index.json").write_text(json.dumps(index), encoding="utf-8")

    def fake_enrich(rows, *, ticker, company_name):
        return [
            {
                **rows[0],
                "url": "https://www.investegate.co.uk/announcement/rns/itv--itv/fy/1",
                "source": "investegate_resolved",
                "period": "annual",
            }
        ]

    monkeypatch.setattr(
        "value_investor.research.filings.enrich_filing_rows",
        fake_enrich,
    )
    monkeypatch.setattr(
        "value_investor.research.filings.fetch_filing_body",
        lambda url: "Annual results narrative " + ("x" * 220),
    )
    result = refetch_investegate_filing_bodies(
        filings_dir,
        ticker="ITV.L",
        company_name="ITV plc",
        max_bodies=5,
    )
    assert result["attempted"] == 1
    assert result["fetched"] == 1
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    assert saved["filings"][0]["has_body"] is True
    assert saved["filings"][0]["period"] == "annual"
    assert (filings_dir / "bodies" / "gnews1.txt").exists()


def test_fetch_filing_body_rejects_unresolved_google_news_url(monkeypatch):
    monkeypatch.setattr(
        "value_investor.research.filings.resolve_google_news_publisher_url",
        lambda url: None,
    )
    assert fetch_filing_body("https://news.google.com/rss/articles/CBMiabc?oc=5") is None


def test_refetch_investegate_rejects_unresolved_google_news_wrapper(tmp_path, monkeypatch):
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    index = {
        "ticker": "RIO.L",
        "company_name": "Rio Tinto Group",
        "filings": [
            {
                "id": "gnews_stuck",
                "source": "google_news_investegate",
                "headline": "Rio Tinto trading update - Investegate",
                "published_at": "2026-03-05T00:00:00+00:00",
                "url": "https://news.google.com/rss/articles/stuck?oc=5",
                "period": "trading_update",
                "has_body": False,
                "body_path": None,
                "priority": 90,
            }
        ],
    }
    (filings_dir / "filings_index.json").write_text(json.dumps(index), encoding="utf-8")
    monkeypatch.setattr(
        "value_investor.research.filings.enrich_filing_rows",
        lambda rows, *, ticker, company_name: list(rows),
    )
    monkeypatch.setattr(
        "value_investor.research.filings.fetch_filing_body",
        lambda url: (_ for _ in ()).throw(AssertionError("should not fetch")),
    )
    result = refetch_investegate_filing_bodies(
        filings_dir,
        ticker="RIO.L",
        company_name="Rio Tinto Group",
        max_bodies=5,
    )
    assert result["attempted"] == 1
    assert result["fetched"] == 0
    assert result["google_news_rejected"] == 1


def test_refetch_investegate_resolves_google_news_at_fetch_time_eng_20261110_01(
    tmp_path, monkeypatch
):
    """eng-20261110-01: unified RNS fetch resolves Google News at refetch and persists LSE PDF body."""
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    gnews = "https://news.google.com/rss/articles/CBMiabc?oc=5"
    lse_pdf = "http://www.rns-pdf.londonstockexchange.com/rns/3965V_1-2026-3-4.pdf"
    index = {
        "ticker": "ITV.L",
        "company_name": "ITV plc",
        "filings": [
            {
                "id": "gnews_lse",
                "source": "google_news_investegate",
                "headline": "ITV plc Full Year Results 2025 - Investegate",
                "published_at": "2026-03-05T00:00:00+00:00",
                "url": gnews,
                "period": "annual",
                "has_body": False,
                "body_path": None,
                "priority": 120,
            }
        ],
    }
    (filings_dir / "filings_index.json").write_text(json.dumps(index), encoding="utf-8")
    monkeypatch.setattr(
        "value_investor.research.filings.enrich_filing_rows",
        lambda rows, *, ticker, company_name: list(rows),
    )
    monkeypatch.setattr(
        "value_investor.research.filings.resolve_google_news_publisher_url",
        lambda url: lse_pdf if "news.google.com" in str(url) else url,
    )
    pdf_body = (
        "ITV plc full year results for the year ended 31 December 2025 with revenue metrics. "
        + ("x" * 220)
    )
    monkeypatch.setattr(
        "value_investor.research.filings.fetch_filing_body",
        lambda url, **kwargs: pdf_body if url == lse_pdf else None,
    )
    result = refetch_investegate_filing_bodies(
        filings_dir,
        ticker="ITV.L",
        company_name="ITV plc",
        max_bodies=5,
    )
    assert result["attempted"] == 1
    assert result["fetched"] == 1
    # enrich left the Google News wrapper; unified fetch resolved it at refetch time.
    assert result["google_news_rejected"] == 1
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    row = saved["filings"][0]
    assert row["has_body"] is True
    assert row["url"] == lse_pdf
    assert row["source"] == "investegate_resolved"
    assert (filings_dir / "bodies" / "gnews_lse.txt").exists()


def test_refetch_investegate_fetches_direct_lse_pdf_url(tmp_path, monkeypatch):
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    lse_pdf = "http://www.rns-pdf.londonstockexchange.com/rns/3965V_1-2026-3-4.pdf"
    index = {
        "ticker": "SHEL.L",
        "company_name": "Shell plc",
        "filings": [
            {
                "id": "lse_pdf1",
                "source": "investegate_resolved",
                "headline": "Shell plc Full Year Results",
                "published_at": "2026-02-05T00:00:00+00:00",
                "url": lse_pdf,
                "period": "annual",
                "has_body": False,
                "body_path": None,
                "priority": 100,
            }
        ],
    }
    (filings_dir / "filings_index.json").write_text(json.dumps(index), encoding="utf-8")
    monkeypatch.setattr(
        "value_investor.research.filings.enrich_filing_rows",
        lambda rows, *, ticker, company_name: list(rows),
    )
    monkeypatch.setattr(
        "value_investor.research.filings.fetch_filing_body",
        lambda url: "Annual results narrative " + ("x" * 220),
    )
    result = refetch_investegate_filing_bodies(
        filings_dir,
        ticker="SHEL.L",
        company_name="Shell plc",
        max_bodies=5,
    )
    assert result["attempted"] == 1
    assert result["fetched"] == 1
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    assert saved["filings"][0]["has_body"] is True
    assert (filings_dir / "bodies" / "lse_pdf1.txt").exists()


def test_validate_rns_filing_body_rejects_investegate_ai_summary():
    row = {
        "headline": "ITV plc Interim Results to 30 June 2026",
        "period": "interim",
    }
    summary_body = (
        "BETA Close X ITV plc reported solid interim results for the six months ended "
        "30 June 2026, with total group revenue up 2% to £1,887 million." + ("x" * 220)
    )
    assert _is_investegate_ai_summary_body(summary_body) is True
    valid, reason = _validate_rns_filing_body_content(
        row,
        summary_body,
        company_name="ITV plc",
        ticker="ITV.L",
    )
    assert valid is False
    assert reason == "investegate_summary"


def test_eng_20260921_01_extract_investegate_html_strips_beta_wrapper_for_gftu_buyback():
    """GFTU.L buyback RNS pages pair BETA Close X blurbs with full text after Disclaimer*."""
    html = """
    <html><body>
    <h1>Transaction in Own Shares</h1>
    <p>BETA Close X Grafton Group PLC has purchased 29,474 ordinary shares on the London
    Stock Exchange on September 16, 2026, as part of its GBP 25,000,000 share buyback
    program.</p>
    <p>Disclaimer* Grafton Group PLC 17 September 2026 TRANSACTION IN OWN SHARES
    17 September 2026 Grafton Group plc ("Grafton" or the "Company") announces that on
    16 September 2026 it purchased, for cancellation, the following number of ordinary shares
    of EUR0.05 each in the Company on the London Stock Exchange from Deutsche Bank AG,
    London Branch as part of its GBP 25,000,000 share buyback programme.</p>
    <div>Related announcements</div>
    </body></html>
    """
    text = _extract_investegate_html_text(html)
    assert not text.startswith("BETA Close X")
    assert "TRANSACTION IN OWN SHARES" in text
    assert "Deutsche Bank" in text
    assert _is_investegate_ai_summary_body(text) is False


def test_eng_20260921_01_refetch_investegate_persists_gftu_buyback_body(
    monkeypatch, tmp_path: Path
):
    from value_investor.research.filings import refetch_investegate_filing_bodies

    filings_dir = tmp_path / "filings"
    bodies_dir = filings_dir / "bodies"
    bodies_dir.mkdir(parents=True)
    investegate_url = (
        "https://www.investegate.co.uk/announcement/rns/"
        "grafton-group-ut-cdi---gftu/transaction-in-own-shares/9776217"
    )
    html = """
    <html><body>
    <h1>Transaction in Own Shares</h1>
    <p>BETA Close X Grafton Group PLC has purchased ordinary shares as part of its buyback.</p>
    <p>Disclaimer* Grafton Group PLC 17 September 2026 TRANSACTION IN OWN SHARES
    Grafton Group plc announces that on 16 September 2026 it purchased ordinary shares
    for cancellation on the London Stock Exchange from Deutsche Bank AG, London Branch
    as part of its share buyback programme. The volume weighted average price paid was
    GBP 9.579934 per share and the highest price paid was GBP 9.6500 per share.</p>
    <p>The Company intends to cancel the purchased shares and holds them in treasury until
    cancellation. Total shares purchased in the programme to date are disclosed in the
    accompanying table together with aggregate consideration and daily transaction counts
    for the London Stock Exchange market on which the shares were repurchased. This
    announcement does not update revenue, profit, cash flow or dividend guidance for the
    group and is issued solely under the buyback programme disclosure requirements.</p>
    </body></html>
    """
    (filings_dir / "filings_index.json").write_text(
        json.dumps(
            {
                "filings": [
                    {
                        "id": "038f9a3e8161ee1b",
                        "source": "investegate_direct",
                        "headline": "Transaction in Own Shares",
                        "published_at": "2026-09-17T00:00:00+00:00",
                        "url": investegate_url,
                        "period": "other",
                        "has_body": False,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    def fake_get(url, headers=None, timeout=60):
        if url == investegate_url:
            return html.encode("utf-8")
        raise AssertionError(url)

    monkeypatch.setattr("value_investor.research.filings._http_get", fake_get)
    monkeypatch.setattr(
        "value_investor.research.filings.enrich_filing_rows",
        lambda rows, *, ticker, company_name: list(rows),
    )
    monkeypatch.setattr(
        "value_investor.research.filings.filter_misattributed_filings",
        lambda rows, **kwargs: list(rows),
    )
    result = refetch_investegate_filing_bodies(
        filings_dir,
        ticker="GFTU.L",
        company_name="Grafton Group plc",
        max_bodies=5,
    )
    assert result["attempted"] == 1
    assert result["fetched"] == 1
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    assert saved["filings"][0]["has_body"] is True
    body_text = (bodies_dir / "038f9a3e8161ee1b.txt").read_text(encoding="utf-8")
    assert "TRANSACTION IN OWN SHARES" in body_text
    assert not body_text.startswith("BETA Close X")


def test_dedupe_rns_results_document_rows_itv_h1_prefers_july_announcement(tmp_path: Path):
    """eng-20260918-09: keep d19c5d3b8e0bb46a, not the 30 June period-end duplicate."""
    filings_dir = tmp_path / "filings"
    bodies_dir = filings_dir / "bodies"
    bodies_dir.mkdir(parents=True)
    pdf_url = "http://www.rns-pdf.londonstockexchange.com/rns/6403O_1-2026-7-30.pdf"
    summary_path = bodies_dir / "db26438f6be61fe5.txt"
    statutory_path = bodies_dir / "d19c5d3b8e0bb46a.txt"
    summary_path.write_text(
        "BETA Close X ITV plc reported solid interim results for six months ended 30 June 2026."
        + ("x" * 220),
        encoding="utf-8",
    )
    statutory_path.write_text(
        "ITV plc Interim results for the six months ended 30 June 2026\n"
        "ITV plc’s Interim results for the six months ended 30 June 2026 have been submitted "
        "in full unedited text to the Financial Conduct Authority's " + ("y" * 400),
        encoding="utf-8",
    )
    rows = [
        {
            "id": "db26438f6be61fe5",
            "source": "investegate_resolved",
            "headline": "ITV plc Interim Results to 30 June 2026",
            "published_at": "2026-06-30T07:00:00+00:00",
            "url": pdf_url,
            "period": "interim",
            "has_body": True,
            "body_path": str(summary_path),
        },
        {
            "id": "d19c5d3b8e0bb46a",
            "source": "investegate_direct",
            "headline": "ITV plc Interim Results to 30 June 2026",
            "published_at": "2026-07-31T00:00:00+00:00",
            "url": pdf_url,
            "period": "interim",
            "has_body": True,
            "body_path": str(statutory_path),
        },
    ]
    deduped, pruned = dedupe_rns_results_document_rows(rows, filings_dir=filings_dir)
    assert pruned == 1
    assert len(deduped) == 1
    assert deduped[0]["id"] == "d19c5d3b8e0bb46a"
    assert deduped[0]["body_path"] == str(statutory_path)


def test_dedupe_rns_results_document_rows_itv_fy25_prefers_bodied_announcement(tmp_path: Path):
    """eng-20260918-09: FY25 full-year results body 29bdb56d3cedb539 wins over index stub."""
    filings_dir = tmp_path / "filings"
    bodies_dir = filings_dir / "bodies"
    bodies_dir.mkdir(parents=True)
    pdf_url = "http://www.rns-pdf.londonstockexchange.com/rns/3965V_1-2026-3-4.pdf"
    body_path = bodies_dir / "29bdb56d3cedb539.txt"
    body_path.write_text(
        "ITV plc full year results for the year ended 31 December 2025. "
        "Total revenue £4.1bn with final dividend of 5.0p per share. " + ("z" * 400),
        encoding="utf-8",
    )
    rows = [
        {
            "id": "00fcdb28c7a60c97",
            "source": "investegate_direct",
            "headline": "ITV plc Full Year Results 2025",
            "published_at": "2026-03-05T00:00:00+00:00",
            "url": pdf_url,
            "period": "annual",
            "has_body": False,
        },
        {
            "id": "29bdb56d3cedb539",
            "source": "investegate_resolved",
            "headline": "ITV plc Full Year Results 2025",
            "published_at": "2026-03-05T07:02:26+00:00",
            "url": pdf_url,
            "period": "annual",
            "has_body": True,
            "body_path": str(body_path),
        },
    ]
    deduped, pruned = dedupe_rns_results_document_rows(rows, filings_dir=filings_dir)
    assert pruned == 1
    assert deduped[0]["id"] == "29bdb56d3cedb539"


def test_rns_row_needs_body_refetch_flags_investegate_summary(tmp_path: Path):
    filings_dir = tmp_path / "filings"
    bodies_dir = filings_dir / "bodies"
    bodies_dir.mkdir(parents=True)
    body_path = bodies_dir / "db26438f6be61fe5.txt"
    body_path.write_text(
        "BETA Close X ITV plc reported interim results." + ("x" * 220),
        encoding="utf-8",
    )
    row = {
        "id": "db26438f6be61fe5",
        "source": "investegate_resolved",
        "url": "http://www.rns-pdf.londonstockexchange.com/rns/6403O_1-2026-7-30.pdf",
        "has_body": True,
        "body_path": str(body_path),
        "period": "interim",
    }
    assert _rns_row_needs_body_refetch(row, filings_dir) is True


def test_sanitize_filings_index_itv_dedupes_fy25_h1_and_sky_sale(tmp_path: Path):
    """eng-20260918-10: ingest-improvement sanitize collapses ITV duplicate RNS rows."""
    filings_dir = tmp_path / "filings"
    bodies_dir = filings_dir / "bodies"
    bodies_dir.mkdir(parents=True)
    fy_pdf = "http://www.rns-pdf.londonstockexchange.com/rns/3965V_1-2026-3-4.pdf"
    h1_pdf = "http://www.rns-pdf.londonstockexchange.com/rns/6403O_1-2026-7-30.pdf"
    sky_url = (
        "https://www.investegate.co.uk/announcement/rns/itv--itv/"
        "sale-of-itv-m-e-business-to-sky-/9652927"
    )
    fy_body = bodies_dir / "29bdb56d3cedb539.txt"
    h1_body = bodies_dir / "d19c5d3b8e0bb46a.txt"
    sky_body = bodies_dir / "10f52d865099383d.txt"
    fy_body.write_text(
        "ITV plc full year results for the year ended 31 December 2025." + ("z" * 400)
    )
    h1_body.write_text(
        "ITV plc Interim results for the six months ended 30 June 2026 have been submitted "
        "in full unedited text to the Financial Conduct Authority's " + ("y" * 400),
        encoding="utf-8",
    )
    sky_body.write_text(
        "SALE OF ITV M&E BUSINESS TO SKY — up to £1.6bn consideration." + ("s" * 400),
        encoding="utf-8",
    )
    (filings_dir / "filings_index.json").write_text(
        json.dumps(
            {
                "filings": [
                    {
                        "id": "00fcdb28c7a60c97",
                        "source": "investegate_direct",
                        "headline": "ITV plc Full Year Results 2025",
                        "published_at": "2026-03-05T00:00:00+00:00",
                        "url": fy_pdf,
                        "period": "annual",
                        "has_body": False,
                    },
                    {
                        "id": "29bdb56d3cedb539",
                        "source": "investegate_resolved",
                        "headline": "ITV plc Full Year Results 2025",
                        "published_at": "2026-03-05T07:02:26+00:00",
                        "url": fy_pdf,
                        "period": "annual",
                        "has_body": True,
                        "body_path": str(fy_body),
                    },
                    {
                        "id": "db26438f6be61fe5",
                        "source": "investegate_resolved",
                        "headline": "ITV plc Interim Results to 30 June 2026",
                        "published_at": "2026-06-30T07:00:00+00:00",
                        "url": h1_pdf,
                        "period": "interim",
                        "has_body": True,
                        "body_path": str(bodies_dir / "db26438f6be61fe5.txt"),
                    },
                    {
                        "id": "d19c5d3b8e0bb46a",
                        "source": "investegate_direct",
                        "headline": "ITV plc Interim Results to 30 June 2026",
                        "published_at": "2026-07-31T00:00:00+00:00",
                        "url": h1_pdf,
                        "period": "interim",
                        "has_body": True,
                        "body_path": str(h1_body),
                    },
                    {
                        "id": "0b0a4b2e4b15d060",
                        "source": "investegate_direct",
                        "headline": "SALE OF ITV M&E BUSINESS TO SKY",
                        "published_at": "2026-07-06T00:00:00+00:00",
                        "url": sky_url,
                        "period": "other",
                        "has_body": True,
                        "body_path": str(sky_body),
                        "priority": 0,
                    },
                    {
                        "id": "10f52d865099383d",
                        "source": "investegate_resolved",
                        "headline": "SALE OF ITV M&E BUSINESS TO SKY",
                        "published_at": "2026-07-06T06:06:26+00:00",
                        "url": sky_url,
                        "period": "other",
                        "has_body": True,
                        "body_path": str(sky_body),
                        "priority": 0,
                    },
                ],
                "summary": {"total": 6, "with_body": 5, "annual": 2, "interim": 2, "other": 2},
            }
        ),
        encoding="utf-8",
    )
    (bodies_dir / "db26438f6be61fe5.txt").write_text(
        "BETA Close X ITV plc reported interim results." + ("x" * 220),
        encoding="utf-8",
    )
    result = sanitize_filings_index(
        filings_dir,
        company_name="ITV plc",
        ticker="ITV.L",
    )
    assert result["pruned"] == 3
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    ids = {row["id"] for row in saved["filings"]}
    assert ids == {"29bdb56d3cedb539", "d19c5d3b8e0bb46a", "10f52d865099383d"}


def test_select_research_filing_slot_rows_itv_reserves_sky_sale(tmp_path: Path):
    """eng-20260918-10: three filing slots = FY25 + H1 statutory + Sky sale body."""
    filings_dir = tmp_path / "filings"
    bodies_dir = filings_dir / "bodies"
    bodies_dir.mkdir(parents=True)
    rows = [
        {
            "id": "29bdb56d3cedb539",
            "headline": "ITV plc Full Year Results 2025",
            "published_at": "2026-03-05T07:02:26+00:00",
            "period": "annual",
            "has_body": True,
            "body_path": str(bodies_dir / "fy.txt"),
        },
        {
            "id": "c91ecd81d49aebc2",
            "headline": "Annual Report and Accounts and Notice of AGM",
            "published_at": "2026-03-27T00:00:00+00:00",
            "period": "annual",
            "has_body": True,
            "body_path": str(bodies_dir / "agm.txt"),
        },
        {
            "id": "d19c5d3b8e0bb46a",
            "headline": "ITV plc Interim Results to 30 June 2026",
            "published_at": "2026-07-31T00:00:00+00:00",
            "period": "interim",
            "has_body": True,
            "body_path": str(bodies_dir / "h1.txt"),
        },
        {
            "id": "10f52d865099383d",
            "headline": "SALE OF ITV M&E BUSINESS TO SKY",
            "published_at": "2026-07-06T06:06:26+00:00",
            "period": "other",
            "has_body": True,
            "body_path": str(bodies_dir / "sky.txt"),
            "priority": 70,
        },
        {
            "id": "screen_noise",
            "headline": "Total Voting Rights",
            "published_at": "2026-08-01T00:00:00+00:00",
            "period": "other",
            "has_body": True,
            "body_path": str(bodies_dir / "tvr.txt"),
            "priority": 0,
        },
    ]
    for name in ("fy.txt", "agm.txt", "h1.txt", "sky.txt", "tvr.txt"):
        (bodies_dir / name).write_text("x" * 300, encoding="utf-8")
    picked = select_research_filing_slot_rows(rows, filings_dir=filings_dir, max_filing_slots=3)
    assert [row["id"] for row in picked] == [
        "29bdb56d3cedb539",
        "d19c5d3b8e0bb46a",
        "10f52d865099383d",
    ]


def test_select_research_filing_slot_rows_itv_prefers_sky_over_q1_trading_update(
    tmp_path: Path,
):
    """eng-20260918-14: transformative sale RNS wins the third slot over a trading update."""
    filings_dir = tmp_path / "filings"
    bodies_dir = filings_dir / "bodies"
    bodies_dir.mkdir(parents=True)
    rows = [
        {
            "id": "29bdb56d3cedb539",
            "headline": "ITV plc Full Year Results 2025",
            "published_at": "2026-03-05T07:02:26+00:00",
            "period": "annual",
            "has_body": True,
            "body_path": str(bodies_dir / "fy.txt"),
        },
        {
            "id": "d19c5d3b8e0bb46a",
            "headline": "ITV plc Interim Results to 30 June 2026",
            "published_at": "2026-07-31T00:00:00+00:00",
            "period": "interim",
            "has_body": True,
            "body_path": str(bodies_dir / "h1.txt"),
        },
        {
            "id": "10f52d865099383d",
            "headline": "SALE OF ITV M&E BUSINESS TO SKY",
            "published_at": "2026-07-06T06:06:26+00:00",
            "period": "other",
            "has_body": True,
            "body_path": str(bodies_dir / "sky.txt"),
        },
        {
            "id": "q1_trading_2026",
            "headline": "ITV plc Q1 2026 Trading Update",
            "published_at": "2026-04-30T00:00:00+00:00",
            "period": "trading_update",
            "has_body": True,
            "body_path": str(bodies_dir / "q1.txt"),
        },
    ]
    for name in ("fy.txt", "h1.txt", "sky.txt", "q1.txt"):
        (bodies_dir / name).write_text("x" * 300, encoding="utf-8")
    picked = select_research_filing_slot_rows(rows, filings_dir=filings_dir, max_filing_slots=3)
    assert [row["id"] for row in picked] == [
        "29bdb56d3cedb539",
        "d19c5d3b8e0bb46a",
        "10f52d865099383d",
    ]


def test_enrich_filing_rows_promotes_itv_sky_sale_priority():
    rows = enrich_filing_rows(
        [
            {
                "id": "10f52d865099383d",
                "headline": "SALE OF ITV M&E BUSINESS TO SKY",
                "period": "other",
                "has_body": True,
            }
        ],
        ticker="ITV.L",
        company_name="ITV plc",
    )
    assert rows[0]["priority"] >= 70


def test_apply_headline_period_itv_material_financing_and_buyback_priority():
    """eng-20260918-14: consent and buyback programme RNS keep refetch priority."""
    consent = _apply_headline_period(
        {
            "headline": "Consent Solicitation in respect of 2026 and 2032 Notes",
            "period": "annual",
        }
    )
    assert consent["period"] == "other"
    assert consent["priority"] >= 68

    buyback = _apply_headline_period(
        {
            "headline": "Commencement of Share Buyback Programme",
            "period": "annual",
        }
    )
    assert buyback["period"] == "other"
    assert buyback["priority"] >= 65


def test_is_statutory_results_headline_excludes_q1_trading_update():
    assert _is_statutory_results_headline("ITV plc Q1 2026 Trading Update") is False
    assert _is_statutory_results_headline("ITV Plc 2025 FY Results Presentation") is False


def test_refetch_investegate_prioritises_itv_sky_before_consent(tmp_path: Path, monkeypatch):
    """eng-20260918-14: refetch budget fetches Sky sale before notes consent when capped."""
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    fetch_order: list[str] = []

    def fake_fetch(url):
        fetch_order.append(url)
        return ("Narrative " + ("x" * 240), None)

    index = {
        "ticker": "ITV.L",
        "company_name": "ITV plc",
        "filings": [
            {
                "id": "consent_notes",
                "source": "investegate_resolved",
                "headline": "Consent Solicitation in respect of 2026 and 2032 Notes",
                "published_at": "2026-07-20T00:00:00+00:00",
                "url": "https://www.investegate.co.uk/announcement/rns/itv--itv/consent/1",
                "period": "other",
                "has_body": False,
                "priority": 0,
            },
            {
                "id": "10f52d865099383d",
                "source": "investegate_resolved",
                "headline": "SALE OF ITV M&E BUSINESS TO SKY",
                "published_at": "2026-07-06T06:06:26+00:00",
                "url": "https://www.investegate.co.uk/announcement/rns/itv--itv/sky-sale/1",
                "period": "other",
                "has_body": False,
                "priority": 70,
            },
        ],
    }
    (filings_dir / "filings_index.json").write_text(json.dumps(index), encoding="utf-8")
    monkeypatch.setattr(
        "value_investor.research.filings.enrich_filing_rows",
        lambda rows, *, ticker, company_name: list(rows),
    )
    monkeypatch.setattr(
        "value_investor.research.filings.filter_misattributed_filings",
        lambda rows, **kwargs: list(rows),
    )
    monkeypatch.setattr(
        "value_investor.research.filings._fetch_rns_filing_body_for_refetch",
        lambda url: fake_fetch(url),
    )
    result = refetch_investegate_filing_bodies(
        filings_dir,
        ticker="ITV.L",
        company_name="ITV plc",
        max_bodies=1,
    )
    assert result["fetched"] == 1
    assert fetch_order == [
        "https://www.investegate.co.uk/announcement/rns/itv--itv/sky-sale/1",
    ]
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    by_id = {row["id"]: row for row in saved["filings"]}
    assert by_id["10f52d865099383d"]["has_body"] is True
    assert by_id["consent_notes"]["has_body"] is False


def test_refetch_investegate_prioritises_itv_statutory_interim_before_sky_sale(
    tmp_path: Path, monkeypatch
):
    """eng-20260918-12: annual/interim numbers gaps refetch before transformative M&A RNS."""
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    fetch_order: list[str] = []

    def fake_fetch(url):
        fetch_order.append(url)
        return ("Statutory interim narrative " + ("x" * 220), None)

    index = {
        "ticker": "ITV.L",
        "company_name": "ITV plc",
        "filings": [
            {
                "id": "10f52d865099383d",
                "source": "investegate_resolved",
                "headline": "SALE OF ITV M&E BUSINESS TO SKY",
                "published_at": "2026-07-06T06:06:26+00:00",
                "url": "https://www.investegate.co.uk/announcement/rns/itv--itv/sky-sale/1",
                "period": "other",
                "has_body": False,
                "priority": 70,
            },
            {
                "id": "d19c5d3b8e0bb46a",
                "source": "investegate_resolved",
                "headline": "ITV plc Interim Results to 30 June 2026",
                "published_at": "2026-07-31T00:00:00+00:00",
                "url": "https://www.investegate.co.uk/announcement/rns/itv--itv/interim-2026/1",
                "period": "interim",
                "has_body": False,
                "priority": 120,
            },
        ],
    }
    (filings_dir / "filings_index.json").write_text(json.dumps(index), encoding="utf-8")
    monkeypatch.setattr(
        "value_investor.research.filings.enrich_filing_rows",
        lambda rows, *, ticker, company_name: list(rows),
    )
    monkeypatch.setattr(
        "value_investor.research.filings.filter_misattributed_filings",
        lambda rows, **kwargs: list(rows),
    )
    monkeypatch.setattr(
        "value_investor.research.filings._fetch_rns_filing_body_for_refetch",
        lambda url: fake_fetch(url),
    )
    result = refetch_investegate_filing_bodies(
        filings_dir,
        ticker="ITV.L",
        company_name="ITV plc",
        max_bodies=1,
    )
    assert result["fetched"] == 1
    assert fetch_order == [
        "https://www.investegate.co.uk/announcement/rns/itv--itv/interim-2026/1",
    ]
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    by_id = {row["id"]: row for row in saved["filings"]}
    assert by_id["d19c5d3b8e0bb46a"]["has_body"] is True
    assert by_id["10f52d865099383d"]["has_body"] is False


def test_refetch_investegate_itv_q3_2026_trading_update(tmp_path: Path, monkeypatch):
    """eng-20261113-02: igc-20261113-02 leftover — Nov 2026 Q3 TU Investegate slug with trailing dash."""
    from value_investor.research.filings import refetch_investegate_filing_bodies

    filings_dir = tmp_path / "filings"
    bodies_dir = filings_dir / "bodies"
    bodies_dir.mkdir(parents=True)
    q3_url = (
        "https://www.investegate.co.uk/announcement/rns/itv--itv/itv-plc-q3-trading-update-/9868646"
    )
    q3_body = (
        "Disclaimer* ITV PLC 11 November 2026 ITV plc Q3 Trading Update for the nine months "
        "to 30 September 2026 Total advertising revenue grew 2% with ITV Studios revenue up 4%. "
    ) + ("x" * 400)
    (filings_dir / "filings_index.json").write_text(
        json.dumps(
            {
                "filings": [
                    {
                        "id": "7eca999143e33602",
                        "source": "investegate_direct",
                        "headline": "ITV plc Q3 Trading Update",
                        "published_at": "2026-11-11T00:00:00+00:00",
                        "url": q3_url,
                        "period": "trading_update",
                        "has_body": False,
                        "priority": 80,
                    }
                ],
                "summary": {"total": 1, "with_body": 0, "trading_update": 1},
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "value_investor.research.filings.enrich_filing_rows",
        lambda rows, *, ticker, company_name: list(rows),
    )
    monkeypatch.setattr(
        "value_investor.research.filings.filter_misattributed_filings",
        lambda rows, **kwargs: list(rows),
    )
    monkeypatch.setattr(
        "value_investor.research.filings._fetch_rns_filing_body_for_refetch",
        lambda url: (q3_body, None) if url == q3_url else (None, None),
    )
    result = refetch_investegate_filing_bodies(
        filings_dir,
        ticker="ITV.L",
        company_name="ITV plc",
        max_bodies=2,
    )
    assert result["attempted"] == 1
    assert result["fetched"] == 1
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    row = saved["filings"][0]
    assert row["has_body"] is True
    assert "Q3 Trading Update" in (bodies_dir / "7eca999143e33602.txt").read_text(encoding="utf-8")


def test_refetch_ir_allowlist_itv_statutory_report_before_presentation(tmp_path: Path, monkeypatch):
    """eng-20260918-12: IR refetch prefers H1 statutory report over results deck when capped."""
    allowlist_path = tmp_path / "empty_ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()

    rows = fetch_filings_ir_allowlist("ITV.L", path=allowlist_path)
    statutory_url = next(row["url"] for row in rows if "2026-half-year-report" in row["url"])
    deck_url = next(
        row["url"]
        for row in rows
        if row["period"] == "interim" and "presentation" in row["url"].lower()
    )
    import hashlib

    def row_for(url: str, period: str) -> dict:
        digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]
        return {
            "id": f"ir_{digest}",
            "source": "ir_allowlist",
            "headline": f"IR allowlist document — {url.rsplit('/', 1)[-1]}",
            "url": url,
            "period": period,
            "has_body": False,
            "body_path": None,
            "priority": 130,
        }

    (filings_dir / "filings_index.json").write_text(
        json.dumps({"filings": [row_for(deck_url, "interim"), row_for(statutory_url, "interim")]}),
        encoding="utf-8",
    )
    fetch_order: list[str] = []

    def fake_fetch(url):
        fetch_order.append(url)
        return "ITV plc Interim results six months ended 30 June 2026 free cash flow £40m " + (
            "z" * 220
        )

    monkeypatch.setattr(
        "value_investor.research.filings.merge_ir_allowlist_filings",
        lambda *args, **kwargs: {"added": 0, "total_allowlist": 2, "note": "test"},
    )
    monkeypatch.setattr(
        "value_investor.research.filings.fetch_filing_body",
        lambda url: fake_fetch(url) if url in {statutory_url, deck_url} else None,
    )
    monkeypatch.setattr(
        "value_investor.research.filings._fetch_ir_pdf_alternate_candidates",
        lambda _url: [],
    )
    monkeypatch.setattr(
        "value_investor.research.filings.fetch_filings_investegate_company",
        lambda **kwargs: [],
    )

    result = refetch_ir_allowlist_filing_bodies(
        filings_dir,
        "ITV.L",
        company_name="ITV plc",
        max_bodies=1,
        allowlist_path=allowlist_path,
    )
    assert result["fetched"] == 1
    assert fetch_order == [statutory_url]


def test_parse_statutory_interim_results_highlights_itv_h1_2026():
    """eng-20260918-15: H1 statutory report prose yields interim FCF/EPS for empty Yahoo quarterlies."""
    from value_investor.research.filings import parse_statutory_interim_results_highlights

    body = (
        "ITV plc Interim results for the six months ended 30 June 2026\n"
        "Adjusted EPS for the period was 2.2p (2025: 1.8p). Statutory EPS increased from 1.2p to 1.5p.\n"
        "Our profit to cash conversion on a 12-month rolling basis was 63% (30 June 2025: 109%), "
        "with free cash flow of £40 million (30 June 2025: £43 million)."
    )
    parsed = parse_statutory_interim_results_highlights(body)
    assert parsed is not None
    assert parsed["free_cash_flow_millions"] == 40.0
    assert parsed["adjusted_eps_pence"] == 2.2
    assert parsed["profit_to_cash_pct"] == 63.0


def test_parse_trading_update_advertising_revenue_itv():
    from value_investor.research.filings import parse_trading_update_advertising_revenue

    body = "ITV plc Q1 2026 Trading Update\nTotal advertising revenue 824 889 (7)\n" + ("x" * 200)
    parsed = parse_trading_update_advertising_revenue(body)
    assert parsed is not None
    assert parsed["current"] == 824.0
    assert parsed["prior"] == 889.0
    assert parsed["change_pct"] == -7.0


def test_parse_disposal_rns_highlights_itv_sky_sale():
    from value_investor.research.filings import parse_disposal_rns_highlights

    body = (
        "SALE OF ITV M&E BUSINESS TO SKY — up to £1.6bn consideration. "
        "Completion subject to CMA clearance." + ("s" * 200)
    )
    parsed = parse_disposal_rns_highlights(body, headline="SALE OF ITV M&E BUSINESS TO SKY")
    assert parsed is not None
    assert parsed["counterparty"] == "Sky"
    assert parsed["headline_consideration_gbp_billions"] == 1.6
    assert parsed["perimeter"] == "itv_me_disposal"


def test_extract_filing_interim_financials_itv_l(tmp_path: Path):
    """eng-20260918-15: ingest-improvement / gap-fill can emit filing_interim_financials.json."""
    from value_investor.research.filings import extract_filing_interim_financials

    filings_dir = tmp_path / "filings"
    bodies_dir = filings_dir / "bodies"
    bodies_dir.mkdir(parents=True)
    h1_body = bodies_dir / "h1_statutory.txt"
    h1_body.write_text(
        "ITV plc Interim results for the six months ended 30 June 2026\n"
        "Adjusted EPS for the period was 2.2p (2025: 1.8p). "
        "with free cash flow of £40 million (30 June 2025: £43 million).",
        encoding="utf-8",
    )
    sky_body = bodies_dir / "sky.txt"
    sky_body.write_text(
        "SALE OF ITV M&E BUSINESS TO SKY — up to £1.6bn consideration." + ("s" * 200),
        encoding="utf-8",
    )
    tu_body = bodies_dir / "q1.txt"
    tu_body.write_text(
        "ITV plc Q1 2026 Trading Update\nTotal advertising revenue 824 889 (7)\n" + ("x" * 200),
        encoding="utf-8",
    )
    (filings_dir / "filings_index.json").write_text(
        json.dumps(
            {
                "filings": [
                    {
                        "id": "h1_statutory",
                        "headline": "IR allowlist document — ITV-plc-2026-half-year-report.pdf",
                        "url": "https://www.itvplc.com/2026-half-year-report.pdf",
                        "period": "interim",
                        "has_body": True,
                        "body_path": str(h1_body),
                        "published_at": "2026-07-31T00:00:00+00:00",
                    },
                    {
                        "id": "10f52d865099383d",
                        "headline": "SALE OF ITV M&E BUSINESS TO SKY",
                        "period": "other",
                        "has_body": True,
                        "body_path": str(sky_body),
                        "published_at": "2026-07-06T06:06:26+00:00",
                    },
                    {
                        "id": "q1_trading",
                        "headline": "ITV plc Q1 2026 Trading Update",
                        "period": "trading_update",
                        "has_body": True,
                        "body_path": str(tu_body),
                        "published_at": "2026-04-30T00:00:00+00:00",
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    sources_dir = tmp_path / "sources"
    payload = extract_filing_interim_financials(
        filings_dir,
        "ITV.L",
        sources_dir=sources_dir,
    )
    assert payload["interim_highlights"]["free_cash_flow_millions"] == 40.0
    assert payload["trading_update_advertising"]["current"] == 824.0
    assert len(payload["corporate_actions"]) == 1
    assert (sources_dir / "filing_interim_financials.json").is_file()


def test_validate_rns_filing_body_accepts_hoc_production_report_eng_20261007_03():
    """eng-20261007-03: HOC.L Q2 production RNS cites interim results; must persist as trading_update."""
    row = {
        "headline": "Q2 2025 Production Report",
        "period": "trading_update",
        "source": "investegate_direct",
        "url": (
            "https://www.investegate.co.uk/announcement/rns/"
            "hochschild-mining--hoc/q2-2025-production-report-/8993243"
        ),
    }
    body = (
        "Q2 2025 Production Report Hochschild Mining plc 23 July 2025. "
        "Operational highlights. Revised guidance for 2025 at our interim results in late August. "
        "Q2 2025 attributable production of 115,666 ounces of gold." + ("x" * 220)
    )
    valid, reason = _validate_rns_filing_body_content(
        row,
        body,
        company_name="Hochschild Mining plc",
        ticker="HOC.L",
    )
    assert valid is True
    assert reason is None


def test_validate_rns_filing_body_rejects_period_mismatch():
    row = {
        "headline": "ITV plc Full Year Results 2025",
        "period": "annual",
    }
    interim_body = (
        "ITV plc half year interim results for six months ended 30 June 2025. "
        "Advertising revenue down 3% with interim dividend maintained." + ("x" * 220)
    )
    valid, reason = _validate_rns_filing_body_content(
        row,
        interim_body,
        company_name="ITV plc",
        ticker="ITV.L",
    )
    assert valid is False
    assert reason == "period_mismatch"

    annual_body = (
        "ITV plc full year results for the year ended 31 December 2025. "
        "Total revenue £3.5bn with final dividend of 5.0p per share." + ("x" * 220)
    )
    valid, reason = _validate_rns_filing_body_content(
        row,
        annual_body,
        company_name="ITV plc",
        ticker="ITV.L",
    )
    assert valid is True
    assert reason is None


def test_validate_rns_filing_body_rejects_misattributed_issuer():
    row = {
        "headline": "ME Group Full Year Results",
        "period": "annual",
    }
    foreign_body = (
        "Dollar General Corporation reports full year results with revenue growth "
        "across rural America stores and strong cash generation." + ("x" * 220)
    )
    valid, reason = _validate_rns_filing_body_content(
        row,
        foreign_body,
        company_name="ME Group International plc",
        ticker="MEGP.L",
    )
    assert valid is False
    assert reason == "issuer_mismatch"


def test_extract_investegate_html_headline_parses_h1():
    html = """
    <html><body>
    <h1>ITV plc Full Year Results 2025</h1>
    <p>Revenue up 3% with final dividend maintained.</p>
    </body></html>
    """
    assert _extract_investegate_html_headline(html) == "ITV plc Full Year Results 2025"


def test_infer_filing_period_from_other_row_headline():
    row = {
        "period": "other",
        "headline": "ITV plc Full Year Results 2025 - Investegate",
        "url": "https://www.investegate.co.uk/announcement/rns/itv--itv/fy/1",
    }
    assert _infer_filing_period_from_row(row) == "annual"


def test_validate_rns_html_headline_match_rejects_period_mismatch():
    row = {
        "headline": "April 2026 Trading Update",
        "period": "trading_update",
        "url": "https://www.hikma.com/media/april-2026-trading-update-vfinal.pdf",
    }
    valid, reason = _validate_rns_html_headline_match(row, "Half Year Interim Results 2026")
    assert valid is False
    assert reason == "headline_mismatch"


def test_validate_rns_filing_body_rejects_other_row_with_mismatched_html_headline():
    row = {
        "headline": "April 2026 Trading Update",
        "period": "other",
        "url": "https://www.hikma.com/media/april-2026-trading-update-vfinal.pdf",
    }
    body = (
        "Hikma Pharmaceuticals PLC trading update April 2026: group revenue growth "
        "2% to 4% and operating profit guidance maintained." + ("x" * 220)
    )
    valid, reason = _validate_rns_filing_body_content(
        row,
        body,
        company_name="Hikma Pharmaceuticals PLC",
        ticker="HIK.L",
        extracted_headline="Half Year Interim Results 2026",
    )
    assert valid is False
    assert reason == "headline_mismatch"


def test_apply_headline_period_upgrades_other_from_body_cues():
    row = {
        "headline": "Results",
        "period": "other",
        "source": "investegate_resolved",
    }
    body_snippet = (
        "FirstGroup plc full year results for the year ended 31 March 2026. "
        "Revenue £5.2bn with adjusted operating profit of £420m."
    )
    updated = _apply_headline_period(row, body_snippet=body_snippet)
    assert updated["period"] == "annual"


def test_is_other_results_rns_row_detects_fy_headline():
    row = {
        "period": "other",
        "headline": "FY2025 Full Year Results - Investegate",
        "has_body": False,
        "url": "https://www.investegate.co.uk/announcement/rns/example/fy/1",
    }
    assert _is_other_results_rns_row(row) is True


def test_refetch_investegate_rejects_html_fallback_headline_mismatch(tmp_path, monkeypatch):
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    index = {
        "ticker": "HIK.L",
        "company_name": "Hikma Pharmaceuticals PLC",
        "filings": [
            {
                "id": "hik_trading",
                "source": "investegate_resolved",
                "headline": "Hikma Pharmaceuticals PLC April 2026 Trading Update",
                "published_at": "2026-04-01T00:00:00+00:00",
                "url": "https://www.investegate.co.uk/announcement/rns/hikma/trading/1",
                "period": "trading_update",
                "has_body": False,
                "body_path": None,
                "priority": 90,
            }
        ],
    }
    (filings_dir / "filings_index.json").write_text(json.dumps(index), encoding="utf-8")
    monkeypatch.setattr(
        "value_investor.research.filings.enrich_filing_rows",
        lambda rows, *, ticker, company_name: list(rows),
    )
    monkeypatch.setattr(
        "value_investor.research.filings.fetch_filing_body",
        lambda url: None,
    )
    interim_body = (
        "Hikma Pharmaceuticals PLC half year interim results for six months ended June 2025. "
        "Revenue up 8% with interim dividend maintained." + ("x" * 220)
    )
    monkeypatch.setattr(
        "value_investor.research.filings._fetch_rns_filing_body_for_refetch",
        lambda url: (interim_body, "Half Year Interim Results 2026"),
    )
    result = refetch_investegate_filing_bodies(
        filings_dir,
        ticker="HIK.L",
        company_name="Hikma Pharmaceuticals PLC",
        max_bodies=5,
    )
    assert result["attempted"] == 1
    assert result["fetched"] == 0
    assert result["body_rejected"] == 1
    assert result["html_fallbacks"] == 1
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    assert saved["filings"][0]["has_body"] is False


def test_refetch_investegate_rejects_duplicate_rns_body_hash(tmp_path, monkeypatch):
    """Reject RNS refetch when fetched body matches another indexed filing's content hash."""
    filings_dir = tmp_path / "filings"
    bodies_dir = filings_dir / "bodies"
    bodies_dir.mkdir(parents=True)
    shared_body = (
        "Hikma Pharmaceuticals PLC half year interim results for six months ended June 2025. "
        "Core revenue grew 6% with adjusted operating profit up 4%." + ("x" * 220)
    )
    content_hash = _ir_body_content_hash(shared_body)
    interim_path = bodies_dir / "hik_interim.txt"
    interim_path.write_text(shared_body, encoding="utf-8")
    index = {
        "ticker": "HIK.L",
        "company_name": "Hikma Pharmaceuticals PLC",
        "filings": [
            {
                "id": "hik_interim",
                "source": "ticker_rns_api",
                "headline": "Hikma Pharmaceuticals PLC Half Year Results 2025",
                "published_at": "2026-08-01T00:00:00+00:00",
                "url": "https://newswire.tickerapp.net/rns/interim.pdf",
                "period": "interim",
                "has_body": True,
                "body_path": str(interim_path),
                "body_content_hash": content_hash,
                "priority": 120,
            },
            {
                "id": "hik_trading",
                "source": "investegate_resolved",
                "headline": "Hikma Pharmaceuticals PLC April 2026 Trading Update",
                "published_at": "2026-04-01T00:00:00+00:00",
                "url": "https://www.investegate.co.uk/announcement/rns/hikma/trading/1",
                "period": "trading_update",
                "has_body": False,
                "body_path": None,
                "priority": 90,
            },
        ],
    }
    (filings_dir / "filings_index.json").write_text(json.dumps(index), encoding="utf-8")
    monkeypatch.setattr(
        "value_investor.research.filings.enrich_filing_rows",
        lambda rows, *, ticker, company_name: list(rows),
    )
    monkeypatch.setattr(
        "value_investor.research.filings._fetch_rns_filing_body_for_refetch",
        lambda url: (shared_body, None),
    )
    result = refetch_investegate_filing_bodies(
        filings_dir,
        ticker="HIK.L",
        company_name="Hikma Pharmaceuticals PLC",
        max_bodies=5,
    )
    assert result["attempted"] == 1
    assert result["fetched"] == 0
    assert result["body_rejected"] == 1
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    trading = next(row for row in saved["filings"] if row["id"] == "hik_trading")
    assert trading["has_body"] is False
    assert not (bodies_dir / "hik_trading.txt").exists()


def test_refetch_ticker_rns_api_stores_body_content_hash(tmp_path, monkeypatch):
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    pdf_url = "https://newswire.tickerapp.net/rns/2026-03-05/1234M/example.content.pdf"
    sample_body = (
        "ME Group International plc full year results for the year ended 31 March 2026. "
        "Revenue increased across all segments." + ("x" * 220)
    )
    index = {
        "ticker": "MEGP.L",
        "company_name": "ME Group International plc",
        "filings": [
            {
                "id": "megp1",
                "source": "ticker_rns_api",
                "headline": "ME Group Full Year Results",
                "published_at": "2026-03-05T00:00:00+00:00",
                "url": pdf_url,
                "period": "annual",
                "has_body": False,
                "body_path": None,
                "priority": 120,
            },
        ],
    }
    (filings_dir / "filings_index.json").write_text(json.dumps(index), encoding="utf-8")
    monkeypatch.setattr(
        "value_investor.research.filings.fetch_rns_filing_body",
        lambda url: (sample_body, None) if url == pdf_url else (None, None),
    )
    result = refetch_ticker_rns_api_filing_bodies(
        filings_dir,
        ticker="MEGP.L",
        company_name="ME Group International plc",
        max_bodies=5,
    )
    assert result["fetched"] == 1
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    row = saved["filings"][0]
    assert row["has_body"] is True
    assert row["body_content_hash"] == _ir_body_content_hash(sample_body)


def test_refetch_investegate_prioritizes_other_results_rows(tmp_path, monkeypatch):
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    index = {
        "ticker": "FGP.L",
        "company_name": "FirstGroup plc",
        "filings": [
            {
                "id": "trivia",
                "source": "investegate_direct",
                "headline": "Total Voting Rights",
                "published_at": "2026-02-01T00:00:00+00:00",
                "url": "https://www.investegate.co.uk/announcement/rns/firstgroup/tvr/1",
                "period": "other",
                "has_body": False,
                "body_path": None,
                "priority": 10,
            },
            {
                "id": "fy_other",
                "source": "investegate_direct",
                "headline": "FY2025 Full Year Results",
                "published_at": "2026-03-05T00:00:00+00:00",
                "url": "https://www.investegate.co.uk/announcement/rns/firstgroup/fy/1",
                "period": "other",
                "has_body": False,
                "body_path": None,
                "priority": 50,
            },
        ],
    }
    (filings_dir / "filings_index.json").write_text(json.dumps(index), encoding="utf-8")
    monkeypatch.setattr(
        "value_investor.research.filings.enrich_filing_rows",
        lambda rows, *, ticker, company_name: list(rows),
    )
    fetch_order: list[str] = []

    def fake_fetch(url):
        fetch_order.append(url)
        return "Annual results narrative " + ("x" * 220)

    monkeypatch.setattr(
        "value_investor.research.filings._fetch_rns_filing_body_for_refetch",
        lambda url: (fake_fetch(url), None),
    )
    result = refetch_investegate_filing_bodies(
        filings_dir,
        ticker="FGP.L",
        company_name="FirstGroup plc",
        max_bodies=1,
    )
    assert result["attempted"] == 2
    assert result["fetched"] == 1
    assert result["other_results_candidates"] == 1
    assert fetch_order[0].endswith("/fy/1")
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    by_id = {row["id"]: row for row in saved["filings"]}
    assert by_id["fy_other"]["has_body"] is True
    assert by_id["fy_other"]["period"] == "annual"
    assert by_id["trivia"]["has_body"] is False


def test_fetch_rns_filing_body_for_refetch_uses_html_fallback(monkeypatch):
    investegate_url = "https://www.investegate.co.uk/announcement/rns/itv--itv/itv-plc-full-year-results-2025/9459201"
    html = (
        """
    <html><body>
    <h1>ITV plc Full Year Results 2025</h1>
    <p>Revenue up 3% with adjusted operating profit ahead of expectations.</p>
    """
        + ("detail " * 120)
        + """
    </body></html>
    """
    )
    monkeypatch.setattr(
        "value_investor.research.filings.fetch_filing_body",
        lambda url, **kwargs: None,
    )
    monkeypatch.setattr(
        "value_investor.research.filings._http_get",
        lambda url, **kwargs: html.encode("utf-8"),
    )
    body, headline = _fetch_rns_filing_body_for_refetch(investegate_url)
    assert headline == "ITV plc Full Year Results 2025"
    assert body is not None
    assert "Full Year Results 2025" in body


def test_fetch_rns_filing_body_for_refetch_lse_html_fallback(monkeypatch):
    """Regression: direct LSE HTML wrapper without embedded PDF uses narrative fallback."""
    lse_html = "https://docs.londonstockexchange.com/rns/itv/fy2025.html"
    page_html = (
        """
    <html><body>
    <h1>ITV plc Full Year Results 2025</h1>
    <p>Revenue increased 3% and operating profit rose with pension deficit reduced.</p>
    """
        + ("detail " * 120)
        + """
    </body></html>
    """
    )
    monkeypatch.setattr(
        "value_investor.research.filings.fetch_filing_body",
        lambda url, **kwargs: None,
    )

    def fake_get(url, headers=None, timeout=60):
        if url == lse_html:
            return page_html.encode("utf-8")
        raise AssertionError(url)

    monkeypatch.setattr("value_investor.research.filings._http_get", fake_get)
    body, headline = _fetch_rns_filing_body_for_refetch(lse_html)
    assert headline == "ITV plc Full Year Results 2025"
    assert body is not None
    assert "Revenue increased" in body


def test_standardise_investegate_lse_fetch_url_decodes_google_news_to_lse(monkeypatch):
    """eng-20260914-01: Google News wrappers must resolve to direct LSE/Investegate fetch URLs."""
    gnews = "https://news.google.com/rss/articles/CBMiabc?oc=5"
    lse_html = "https://docs.londonstockexchange.com/rns/itv/fy2025.html"
    monkeypatch.setattr(
        "value_investor.research.filings.resolve_google_news_publisher_url",
        lambda url: lse_html if "news.google.com" in url else url,
    )
    assert standardise_investegate_lse_fetch_url(gnews) == lse_html


def test_fetch_rns_filing_body_for_refetch_google_news_to_lse_html_fallback(monkeypatch):
    """eng-20260914-01: unresolved PDF path still fetches LSE HTML after Google News decode."""
    gnews = "https://news.google.com/rss/articles/CBMiabc?oc=5"
    lse_html = "https://docs.londonstockexchange.com/rns/itv/fy2025.html"
    page_html = (
        """
    <html><body>
    <h1>ITV plc Full Year Results 2025</h1>
    <p>Revenue increased 3% and operating profit rose with pension deficit reduced.</p>
    """
        + ("detail " * 120)
        + """
    </body></html>
    """
    )
    monkeypatch.setattr(
        "value_investor.research.filings.resolve_google_news_publisher_url",
        lambda url: lse_html if "news.google.com" in url else url,
    )
    monkeypatch.setattr(
        "value_investor.research.filings.fetch_filing_body",
        lambda url, **kwargs: None,
    )

    def fake_get(url, headers=None, timeout=60):
        if url == lse_html:
            return page_html.encode("utf-8")
        raise AssertionError(url)

    monkeypatch.setattr("value_investor.research.filings._http_get", fake_get)
    body, headline = _fetch_rns_filing_body_for_refetch(gnews)
    assert headline == "ITV plc Full Year Results 2025"
    assert body is not None
    assert "Revenue increased" in body


def test_fetch_rns_filing_body_rejects_unresolved_google_news_eng_20261025_01(monkeypatch):
    """eng-20261025-01: unified RNS fetch rejects unresolvable Google News wrappers."""
    gnews = "https://news.google.com/rss/articles/CBMiabc?oc=5"
    monkeypatch.setattr(
        "value_investor.research.filings.resolve_google_news_publisher_url",
        lambda url: url,
    )
    body, headline = fetch_rns_filing_body(gnews)
    assert body is None
    assert headline is None


def test_fetch_rns_filing_body_upgrades_investegate_to_lse_pdf_eng_20261025_01(monkeypatch):
    """eng-20261025-01: unified fetch standardises Investegate HTML to LSE PDF extract."""
    investegate_url = "https://www.investegate.co.uk/announcement/rns/itv--itv/fy/1"
    lse_pdf = "http://www.rns-pdf.londonstockexchange.com/rns/3965V_1-2026-3-4.pdf"
    pdf_text = "ITV plc full year results revenue operating profit " + ("x" * 220)
    calls: list[str] = []

    def fake_standardise(url):
        calls.append(str(url))
        return lse_pdf if "investegate" in str(url) else url

    monkeypatch.setattr(
        "value_investor.research.filings.standardise_investegate_lse_fetch_url",
        fake_standardise,
    )
    monkeypatch.setattr(
        "value_investor.research.filings.fetch_filing_body",
        lambda url, **kwargs: pdf_text if url == lse_pdf else None,
    )
    body, headline = fetch_rns_filing_body(investegate_url)
    assert body == pdf_text
    assert headline is None
    assert lse_pdf in calls or investegate_url in calls


def test_try_persist_rns_retags_period_from_extracted_html_headline_eng_20261025_01(tmp_path):
    """eng-20261025-01: HTML fallback h1 re-tags FY/H1/trading before body persist."""
    from value_investor.research.filings import _try_persist_rns_filing_body

    bodies_dir = tmp_path / "bodies"
    bodies_dir.mkdir()
    row = {
        "id": "itv_fy",
        "source": "investegate_resolved",
        "headline": "Regulatory News Service announcement - Investegate",
        "period": "other",
        "url": "https://docs.londonstockexchange.com/rns/itv/fy2025.html",
    }
    body = (
        "ITV plc commentary for the year ended December 2025 with revenue and profit metrics. "
        + ("x" * 220)
    )
    updated, reason = _try_persist_rns_filing_body(
        row,
        body,
        company_name="ITV plc",
        ticker="ITV.L",
        bodies_dir=bodies_dir,
        extracted_headline="ITV plc Full Year Results 2025",
    )
    assert reason is None
    assert updated["has_body"] is True
    assert updated["period"] == "annual"
    assert "Full Year Results 2025" in updated["headline"]


def test_refetch_investegate_persists_standardised_lse_url(tmp_path, monkeypatch):
    """eng-20260914-01: refetch rewrites Google News index URLs to LSE/Investegate direct links."""
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    gnews = "https://news.google.com/rss/articles/CBMiabc?oc=5"
    lse_html = "https://docs.londonstockexchange.com/rns/itv/fy2025.html"
    index = {
        "ticker": "ITV.L",
        "company_name": "ITV plc",
        "filings": [
            {
                "id": "gnews_lse",
                "source": "google_news_investegate",
                "headline": "ITV plc Full Year Results 2025 - Investegate",
                "published_at": "2026-03-05T00:00:00+00:00",
                "url": gnews,
                "period": "annual",
                "has_body": False,
                "body_path": None,
                "priority": 120,
            }
        ],
    }
    (filings_dir / "filings_index.json").write_text(json.dumps(index), encoding="utf-8")
    monkeypatch.setattr(
        "value_investor.research.filings.resolve_google_news_publisher_url",
        lambda url: lse_html if "news.google.com" in url else url,
    )

    def fake_enrich(rows, *, ticker, company_name):
        resolved = standardise_investegate_lse_fetch_url(str(rows[0]["url"]))
        return [{**rows[0], "url": resolved, "source": "investegate_resolved"}]

    monkeypatch.setattr(
        "value_investor.research.filings.enrich_filing_rows",
        fake_enrich,
    )
    monkeypatch.setattr(
        "value_investor.research.filings._fetch_rns_filing_body_for_refetch",
        lambda url: ("Annual results narrative " + ("x" * 220), None),
    )
    result = refetch_investegate_filing_bodies(
        filings_dir,
        ticker="ITV.L",
        company_name="ITV plc",
        max_bodies=5,
    )
    assert result["fetched"] == 1
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    assert saved["filings"][0]["url"] == lse_html
    assert saved["filings"][0]["source"] == "investegate_resolved"
    assert (filings_dir / "bodies" / "gnews_lse.txt").exists()


def test_ch_row_needs_body_refetch_when_body_marked_truncated(tmp_path):
    from value_investor.research.filings import _ch_row_needs_body_refetch

    bodies_dir = tmp_path / "filings" / "bodies"
    bodies_dir.mkdir(parents=True)
    row_id = "ch_truncated"
    deep_prefix = "Defined benefit pension borrowings covenant going concern cash flow " + (
        "x" * 220
    )
    truncated = deep_prefix + "\n\n[truncated]"
    (bodies_dir / f"{row_id}.txt").write_text(truncated, encoding="utf-8")
    row = {
        "id": row_id,
        "source": "companies_house",
        "has_body": True,
        "body_path": str(bodies_dir / f"{row_id}.txt"),
    }
    assert _ch_row_needs_body_refetch(row, bodies_dir) is True


def test_ch_row_needs_body_refetch_when_lacks_financial_depth(tmp_path):
    from value_investor.research.filings import _ch_row_needs_body_refetch

    filings_dir = tmp_path / "filings" / "bodies"
    filings_dir.mkdir(parents=True)
    row_id = "ch_shallow"
    shallow = "Directors report and strategic overview " + ("x" * 220)
    (filings_dir / f"{row_id}.txt").write_text(shallow, encoding="utf-8")
    row = {
        "id": row_id,
        "source": "companies_house",
        "has_body": True,
        "body_path": str(filings_dir / f"{row_id}.txt"),
    }
    assert _ch_row_needs_body_refetch(row, filings_dir) is True


def test_refetch_companies_house_filing_bodies_refetches_char_truncated_body(tmp_path, monkeypatch):
    """Regression: CH bodies capped at FILINGS_BODY_MAX_CHARS are re-fetched via document-api."""
    filings_dir = tmp_path / "filings"
    bodies_dir = filings_dir / "bodies"
    bodies_dir.mkdir(parents=True)
    row_id = "ch_04967001_MzUyMjc5MjMzMmFkaXF6a2N4"
    ch_url = (
        "https://document-api.company-information.service.gov.uk/document/"
        "7iLf3HQWfOUlSiKOvCISIf9zIePMlIhubeQAUqF0Ivg"
    )
    shallow = (
        "Defined benefit pension borrowings covenant going concern cash flow "
        + ("y" * 400)
        + "\n\n[truncated]"
    )
    refreshed = (
        "Defined benefit pension borrowings covenant going concern cash flow "
        + ("z" * 400)
        + " principal risk related party segment information"
    )
    index = {
        "filings": [
            {
                "id": row_id,
                "source": "companies_house",
                "headline": "Companies House accounts — group",
                "url": ch_url,
                "period": "annual",
                "has_body": True,
                "body_path": str(bodies_dir / f"{row_id}.txt"),
            }
        ],
        "summary": {"total": 1, "with_body": 1},
    }
    (filings_dir / "filings_index.json").write_text(json.dumps(index), encoding="utf-8")
    (bodies_dir / f"{row_id}.txt").write_text(shallow, encoding="utf-8")
    monkeypatch.setattr(
        "value_investor.research.filings._fetch_companies_house_body",
        lambda row: refreshed if row.get("id") == row_id else None,
    )
    result = refetch_companies_house_filing_bodies(filings_dir, max_bodies=3)
    assert result["attempted"] == 1
    assert result["fetched"] == 1
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    row = saved["filings"][0]
    assert row["document_metadata_url"] == ch_url
    assert row["ch_document_id"] == "7iLf3HQWfOUlSiKOvCISIf9zIePMlIhubeQAUqF0Ivg"
    assert "[truncated]" not in (bodies_dir / f"{row_id}.txt").read_text(encoding="utf-8")
    assert "principal risk" in (bodies_dir / f"{row_id}.txt").read_text(encoding="utf-8")


def test_normalize_companies_house_index_rows_maps_document_metadata_url():
    from value_investor.research.filings import normalize_companies_house_index_rows

    ch_url = "https://document-api.company-information.service.gov.uk/document/abc123DocId"
    rows = normalize_companies_house_index_rows(
        [
            {
                "id": "ch_row",
                "headline": "Annual accounts filed",
                "url": ch_url,
                "has_body": False,
            }
        ]
    )
    assert rows[0]["source"] == "companies_house"
    assert rows[0]["document_metadata_url"] == ch_url
    assert rows[0]["ch_document_id"] == "abc123DocId"


def test_normalize_companies_house_index_rows_canonicalizes_content_url():
    """eng-20261110-02: indexed /content URLs must normalize before document-api refetch."""
    from value_investor.research.filings import normalize_companies_house_index_rows

    doc_id = "abc123DocId"
    meta = f"https://document-api.company-information.service.gov.uk/document/{doc_id}"
    content = f"{meta}/content"
    rows = normalize_companies_house_index_rows(
        [
            {
                "id": "ch_content",
                "headline": "Companies House accounts",
                "url": content,
                "has_body": False,
            }
        ]
    )
    assert rows[0]["source"] == "companies_house"
    assert rows[0]["document_metadata_url"] == meta
    assert rows[0]["url"] == meta
    assert rows[0]["ch_document_id"] == doc_id


def test_refetch_companies_house_filing_bodies_content_document_api_url(tmp_path, monkeypatch):
    """eng-20261110-02: refetch uses metadata endpoint when index stores /content URLs."""
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    doc_id = "eng2026111002Doc"
    meta = f"https://document-api.company-information.service.gov.uk/document/{doc_id}"
    content = f"{meta}/content"
    row_id = f"ch_00006400_{doc_id[:8]}"
    index = {
        "filings": [
            {
                "id": row_id,
                "source": "companies_house",
                "headline": "Companies House accounts — group",
                "url": content,
                "document_metadata_url": content,
                "period": "annual",
                "has_body": False,
                "priority": 140,
            }
        ],
        "summary": {"total": 1, "with_body": 0},
    }
    (filings_dir / "filings_index.json").write_text(json.dumps(index), encoding="utf-8")
    pdf_body = "A" * 220 + " statutory accounts pension borrowings covenant going concern"
    seen_meta: list[str] = []

    def fake_body(row):
        seen_meta.append(str(row.get("document_metadata_url") or row.get("url") or ""))
        return pdf_body if row.get("id") == row_id else None

    monkeypatch.setattr(
        "value_investor.research.filings._fetch_companies_house_body",
        fake_body,
    )
    result = refetch_companies_house_filing_bodies(filings_dir, max_bodies=3)
    assert result["attempted"] == 1
    assert result["fetched"] == 1
    assert seen_meta == [meta]
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    assert saved["filings"][0]["document_metadata_url"] == meta
    assert (filings_dir / "bodies" / f"{row_id}.txt").exists()


def test_merge_filings_keeps_companies_house_row_alongside_same_day_rns():
    ch_url = "https://document-api.company-information.service.gov.uk/document/ch1"
    merged = merge_filings(
        [
            {
                "id": "ch_1",
                "source": "companies_house",
                "headline": "Full Year Results",
                "published_at": "2026-03-01T00:00:00+00:00",
                "url": ch_url,
                "document_metadata_url": ch_url,
                "priority": 140,
            }
        ],
        [
            {
                "id": "rns_1",
                "source": "investegate_direct",
                "headline": "Full Year Results",
                "published_at": "2026-03-01T00:00:00+00:00",
                "url": "https://www.investegate.co.uk/announcement/rns/example/fy/1",
                "priority": 120,
            }
        ],
    )
    assert len(merged) == 2
    assert {row["id"] for row in merged} == {"ch_1", "rns_1"}


def test_refetch_companies_house_filing_bodies_retries_shallow_ixbrl_body(tmp_path, monkeypatch):
    """Regression: shallow CH front-matter bodies are re-fetched for pension/borrowings depth."""
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    row_id = "ch_shallow_ixbrl"
    shallow = "Directors report and strategic overview " + ("x" * 220)
    deep = "Defined benefit pension scheme borrowings covenant going concern cash flow " + (
        "x" * 220
    )
    index = {
        "filings": [
            {
                "id": row_id,
                "source": "companies_house",
                "headline": "Companies House accounts",
                "url": "https://document-api.company-information.service.gov.uk/document/ch1",
                "period": "annual",
                "has_body": True,
                "body_path": str(filings_dir / "bodies" / f"{row_id}.txt"),
            }
        ],
        "summary": {"total": 1, "with_body": 1},
    }
    (filings_dir / "filings_index.json").write_text(json.dumps(index), encoding="utf-8")
    bodies_dir = filings_dir / "bodies"
    bodies_dir.mkdir()
    (bodies_dir / f"{row_id}.txt").write_text(shallow, encoding="utf-8")
    monkeypatch.setattr(
        "value_investor.research.filings._fetch_companies_house_body",
        lambda row: deep if row.get("id") == row_id else None,
    )
    result = refetch_companies_house_filing_bodies(filings_dir, max_bodies=3)
    assert result["attempted"] == 1
    assert result["fetched"] == 1
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    assert "borrowings" in (bodies_dir / f"{row_id}.txt").read_text(encoding="utf-8")
    assert saved["filings"][0]["has_body"] is True


def test_refetch_investegate_rejects_misattributed_body(tmp_path, monkeypatch):
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    index = {
        "ticker": "ITV.L",
        "company_name": "ITV plc",
        "filings": [
            {
                "id": "itv_fy",
                "source": "investegate_resolved",
                "headline": "ITV plc Full Year Results 2025",
                "published_at": "2026-03-05T00:00:00+00:00",
                "url": "https://www.investegate.co.uk/announcement/rns/itv--itv/fy/1",
                "period": "annual",
                "has_body": False,
                "body_path": None,
                "priority": 120,
            }
        ],
    }
    (filings_dir / "filings_index.json").write_text(json.dumps(index), encoding="utf-8")
    monkeypatch.setattr(
        "value_investor.research.filings.enrich_filing_rows",
        lambda rows, *, ticker, company_name: list(rows),
    )
    interim_body = (
        "ITV plc half year interim results for six months ended 30 June 2025. "
        "Advertising revenue down 3%." + ("x" * 220)
    )
    monkeypatch.setattr(
        "value_investor.research.filings.fetch_filing_body",
        lambda url: interim_body,
    )
    result = refetch_investegate_filing_bodies(
        filings_dir,
        ticker="ITV.L",
        company_name="ITV plc",
        max_bodies=5,
    )
    assert result["attempted"] == 1
    assert result["fetched"] == 0
    assert result["body_rejected"] == 1
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    assert saved["filings"][0]["has_body"] is False
    assert not (filings_dir / "bodies" / "itv_fy.txt").exists()


def test_refetch_investegate_reclassifies_period_from_body(tmp_path, monkeypatch):
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    index = {
        "ticker": "ITV.L",
        "company_name": "ITV plc",
        "filings": [
            {
                "id": "itv_q1",
                "source": "investegate_resolved",
                "headline": "ITV plc Q1 Trading Update",
                "published_at": "2026-04-01T00:00:00+00:00",
                "url": "https://www.investegate.co.uk/announcement/rns/itv--itv/q1/1",
                "period": "interim",
                "has_body": False,
                "body_path": None,
                "priority": 80,
            }
        ],
    }
    (filings_dir / "filings_index.json").write_text(json.dumps(index), encoding="utf-8")
    monkeypatch.setattr(
        "value_investor.research.filings.enrich_filing_rows",
        lambda rows, *, ticker, company_name: list(rows),
    )
    trading_body = (
        "ITV plc trading update for the three months to 31 March 2026. "
        "Total advertising revenue up 2% with ITV Studios performing ahead of plan." + ("x" * 220)
    )
    monkeypatch.setattr(
        "value_investor.research.filings.fetch_filing_body",
        lambda url: trading_body,
    )
    result = refetch_investegate_filing_bodies(
        filings_dir,
        ticker="ITV.L",
        company_name="ITV plc",
        max_bodies=5,
    )
    assert result["fetched"] == 1
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    assert saved["filings"][0]["period"] == "trading_update"
    assert saved["filings"][0]["has_body"] is True


def test_compose_filing_body_includes_principal_risks_section():
    lead = "Annual report narrative " + ("overview " * 5000)
    risks = (
        "\n\nPRINCIPAL RISKS AND UNCERTAINTIES\n"
        "Legal and regulatory risk: pricing pressure in US generics may intensify. "
        "Product pipeline risk: launch delays could affect revenue guidance." + (" detail " * 800)
    )
    composed = _compose_filing_body_with_depth_sections(lead + risks)
    assert composed is not None
    assert "PRINCIPAL RISKS AND UNCERTAINTIES" in composed
    assert "Legal and regulatory risk" in composed


def test_period_body_coverage_excludes_s838_holding():
    filings = [
        {
            "headline": "Companies House interim accounts",
            "period": "interim",
            "entity_type": "s838_holding",
            "has_body": True,
        },
        {
            "headline": "ME Group Interim Results",
            "period": "interim",
            "entity_type": "consolidated",
            "has_body": False,
        },
    ]
    coverage = period_body_coverage(filings)
    assert coverage["interim"] == {"total": 1, "with_body": 0}


def test_refetch_indexed_without_body_filing_bodies_orchestrates(tmp_path, monkeypatch):
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    (filings_dir / "filings_index.json").write_text(
        json.dumps({"filings": [], "summary": {"with_body": 0}}),
        encoding="utf-8",
    )
    investegate_result = {
        "attempted": 2,
        "fetched": 1,
        "with_body_before": 10,
        "with_body_after": 11,
        "google_news_rejected": 1,
    }
    ticker_rns_result = {
        "attempted": 1,
        "fetched": 1,
        "with_body_before": 11,
        "with_body_after": 12,
        "pruned": 0,
    }
    monkeypatch.setattr(
        "value_investor.research.filings.refetch_investegate_filing_bodies",
        lambda *args, **kwargs: dict(investegate_result),
    )
    monkeypatch.setattr(
        "value_investor.research.filings.refetch_ticker_rns_api_filing_bodies",
        lambda *args, **kwargs: dict(ticker_rns_result),
    )
    result = refetch_indexed_without_body_filing_bodies(
        filings_dir,
        ticker="GSK.L",
        company_name="GSK plc",
        max_bodies=20,
    )
    assert result["fetched"] == 2
    assert result["attempted"] == 3
    assert result["with_body_before"] == 10
    assert result["with_body_after"] == 12
    assert result["google_news_rejected"] == 1


def test_resolve_investegate_url_decodes_google_news_to_investegate(monkeypatch):
    from value_investor.research.filings import resolve_investegate_url

    decoded = "https://www.investegate.co.uk/announcement/rns/itv--itv/fy/1"
    monkeypatch.setattr(
        "value_investor.research.filings.resolve_google_news_publisher_url",
        lambda url: decoded,
    )
    row = {
        "url": "https://news.google.com/rss/articles/CBMiabc?oc=5",
        "headline": "ITV plc Full Year Results 2025",
    }
    assert resolve_investegate_url(row, ticker="ITV.L", company_name="ITV plc") == decoded


def test_fetch_filing_body_parses_pdf(monkeypatch):
    monkeypatch.setattr(
        "value_investor.research.filings._http_get",
        lambda url, headers=None, timeout=60: b"%PDF-fake",
    )
    monkeypatch.setattr(
        "value_investor.research.filings._extract_filing_document_text",
        lambda raw, content_type: "A" * 250 + " Annual Report cash flow bridge",
    )
    text = fetch_filing_body("https://example.com/results.pdf")
    assert text is not None
    assert "cash flow bridge" in text


def test_compose_filing_body_with_depth_sections_includes_pension_and_covenant():
    """Regression: depth extract must reach pension, covenant, and adjusting-item notes."""
    early = "Directors' report and strategic overview " * 900
    pension_page = (
        "DEFINED BENEFIT PENSION SCHEME\n"
        "Scheme assets 1,200\n"
        "Present value of obligations 1,450\n"
        "Net pension deficit 250"
    )
    covenant_page = (
        "FINANCIAL COVENANTS\n"
        "Net debt to EBITDA must remain below 3.5x\n"
        "Interest cover covenant headroom 18%"
    )
    adjusting_page = "ADJUSTING ITEMS\nRestructuring costs 45\nAsset impairment 72"
    full = early[:3500] + pension_page + covenant_page + adjusting_page

    text = _compose_filing_body_with_depth_sections(full)
    assert text is not None
    assert "Directors' report" in text
    assert "DEFINED BENEFIT PENSION SCHEME" in text
    assert "Net pension deficit 250" in text
    assert "FINANCIAL COVENANTS" in text
    assert "Interest cover covenant headroom 18%" in text
    assert "ADJUSTING ITEMS" in text
    assert "Asset impairment 72" in text


def test_extract_ixbrl_html_text_splices_late_pension_and_covenant_notes():
    early = "STRATEGIC REPORT revenue increased operating profit rose " * 650
    tail = (
        " DEFINED BENEFIT PENSION obligations 1,450 scheme assets 1,200"
        " FINANCIAL COVENANTS net debt to EBITDA 3.5x headroom adequate"
        " CONSOLIDATED STATEMENT OF CASH FLOW operating activities 90.8"
    )
    html = f"<html><body><div>{early}{tail}</div></body></html>"
    text = _extract_ixbrl_html_text(html)
    assert "STRATEGIC REPORT" in text
    assert "DEFINED BENEFIT PENSION" in text
    assert "FINANCIAL COVENANTS" in text
    assert "CONSOLIDATED STATEMENT OF CASH FLOW" in text


_ITV_IXBRL_FIXTURE_HTML = (
    b'<html xmlns:ix="http://www.xbrl.org/2013/inlineXBRL">'
    b"<body><div>Cover and contents noise only</div>"
    b'<ix:nonNumeric name="core:DescriptionOfPrincipalRisksAndUncertaintiesTextBlock" '
    b'contextRef="FY" escape="true">'
    b"<p>Principal risks and uncertainties include advertising cyclicality, "
    b"regulatory change, and pension funding volatility across the Group.</p>"
    b"</ix:nonNumeric>"
    b'<ix:nonNumeric name="core:PensionsTextBlock" contextRef="FY" escape="true">'
    b"<p>3.8 Pensions - Defined benefit pension surplus of GBP 198 million after "
    b"GBP 65 million of employer contributions and remeasurement gains.</p>"
    b"</ix:nonNumeric>"
    b"</body></html>"
)


def test_extract_ixbrl_html_text_itv_l_tag_blocks_for_risks_and_pension_note():
    """eng-20260918-23: CH iXBRL tag narrative unlocks risks and note 3.8 for ITV.L."""
    text = _extract_ixbrl_html_text(_ITV_IXBRL_FIXTURE_HTML.decode("utf-8"))
    assert "Principal risks and uncertainties" in text
    assert "3.8 Pensions" in text
    assert "Defined benefit pension" in text


def test_ch_row_needs_body_refetch_itv_ocr_with_lone_cash_flow_marker(tmp_path):
    """eng-20260918-23: OCR strategic pages with a lone cash-flow mention still refetch."""
    from value_investor.research.filings import _ch_row_needs_body_refetch

    bodies_dir = tmp_path / "bodies"
    bodies_dir.mkdir()
    row_id = "ch_04967001_MzUyMjc5MjMzMmFkaXF6a2N4"
    ocr_noise = (
        "Cun punpaca ts Metdng What Meiers strategic highlights revenue £3,511m "
        + ("fontsymbol garbled OCR " * 80)
        + " good ree cash flow of leverage 1.0x"
    )
    (bodies_dir / f"{row_id}.txt").write_text(ocr_noise, encoding="utf-8")
    row = {
        "id": row_id,
        "source": "companies_house",
        "has_body": True,
        "body_path": str(bodies_dir / f"{row_id}.txt"),
    }
    assert _ch_row_needs_body_refetch(row, bodies_dir) is True


def test_supplement_garbled_ch_filing_bodies_itv_l_uses_annual_report_pdf(tmp_path, monkeypatch):
    """eng-20260918-23: garbled CH OCR for ITV.L is replaced by FY2025 annual report extract."""
    from value_investor.research.filings import supplement_garbled_ch_filing_bodies

    filings_dir = tmp_path / "filings"
    bodies_dir = filings_dir / "bodies"
    bodies_dir.mkdir(parents=True)
    row_id = "ch_04967001_MzUyMjc5MjMzMmFdiXF6a2N4"
    garbled = (
        "Strategic report chairman statement revenue overview "
        + ("fontsymbol | OCR noise " * 60)
        + " free cash flow conversion 65%"
    )
    annual_body = (
        "Principal risks and uncertainties include advertising cyclicality. "
        "Alternative performance measures reconcile adjusted operating profit to statutory. "
        "Free cash flow footnote: adjusted free cash flow of £212m after pension contributions "
        "and lease payments per note 3.8 Defined benefit pension scheme surplus £198m borrowings "
        "covenant headroom going concern related party segment information cash flow statement."
        + (" consolidated income statement " * 30)
    )
    index = {
        "filings": [
            {
                "id": row_id,
                "source": "companies_house",
                "headline": "Companies House accounts — group",
                "url": "https://document-api.company-information.service.gov.uk/document/x",
                "period": "annual",
                "has_body": True,
                "body_path": str(bodies_dir / f"{row_id}.txt"),
            }
        ],
        "summary": {"total": 1, "with_body": 1},
    }
    (filings_dir / "filings_index.json").write_text(json.dumps(index), encoding="utf-8")
    (bodies_dir / f"{row_id}.txt").write_text(garbled, encoding="utf-8")

    monkeypatch.setattr(
        "value_investor.research.filings.fetch_filings_investegate_company",
        lambda **kwargs: [],
    )
    monkeypatch.setattr(
        "value_investor.research.filings._fetch_fca_nsm_annual_report_body",
        lambda *args, **kwargs: (annual_body, "ir_allowlist"),
    )

    result = supplement_garbled_ch_filing_bodies(
        filings_dir,
        ticker="ITV.L",
        company_name="ITV plc",
        max_bodies=2,
    )
    assert result["supplemented"] == 1
    saved_text = (bodies_dir / f"{row_id}.txt").read_text(encoding="utf-8")
    assert "fontsymbol" not in saved_text
    assert "Principal risks and uncertainties" in saved_text
    assert "Alternative performance measures" in saved_text
    assert "Free cash flow footnote" in saved_text
    saved_index = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    assert saved_index["filings"][0].get("annual_report_supplement_source") == "ir_allowlist"


def test_refetch_uk_primary_filing_bodies_orchestrates_ch_and_lse(tmp_path, monkeypatch):
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    (filings_dir / "filings_index.json").write_text(
        json.dumps({"filings": [], "summary": {"with_body": 0}}),
        encoding="utf-8",
    )
    ch_result = {
        "attempted": 2,
        "fetched": 1,
        "with_body_before": 0,
        "with_body_after": 1,
    }
    rns_result = {
        "investegate": {
            "attempted": 3,
            "fetched": 2,
            "with_body_before": 1,
            "with_body_after": 3,
            "google_news_rejected": 1,
        },
        "ticker_rns": {
            "attempted": 1,
            "fetched": 0,
            "with_body_before": 3,
            "with_body_after": 3,
        },
        "attempted": 4,
        "fetched": 2,
        "with_body_before": 1,
        "with_body_after": 3,
        "google_news_rejected": 1,
    }
    monkeypatch.setattr(
        "value_investor.research.filings.refetch_companies_house_filing_bodies",
        lambda *args, **kwargs: dict(ch_result),
    )
    monkeypatch.setattr(
        "value_investor.research.filings.refresh_uk_filing_listings_into_index",
        lambda *args, **kwargs: {
            "added": 0,
            "added_interim": 0,
            "note": "unchanged",
        },
    )
    monkeypatch.setattr(
        "value_investor.research.filings.reconcile_filings_index_body_flags",
        lambda *args, **kwargs: {
            "restored": 0,
            "with_body_before": 0,
            "with_body_after": 0,
        },
    )
    monkeypatch.setattr(
        "value_investor.research.filings.refetch_indexed_without_body_filing_bodies",
        lambda *args, **kwargs: dict(rns_result),
    )
    residual_result = {
        "attempted": 0,
        "fetched": 0,
        "pruned": 0,
        "with_body_before": 3,
        "with_body_after": 3,
    }
    monkeypatch.setattr(
        "value_investor.research.filings.refetch_residual_filing_bodies",
        lambda *args, **kwargs: dict(residual_result),
    )
    result = refetch_uk_primary_filing_bodies(
        filings_dir,
        ticker="FGP.L",
        company_name="FirstGroup plc",
        max_bodies=20,
    )
    assert result["fetched"] == 3
    assert result["attempted"] == 6
    assert result["with_body_before"] == 0
    assert result["with_body_after"] == 3
    assert result["google_news_rejected"] == 1
    assert result["companies_house"]["fetched"] == 1
    assert result["rns"]["investegate"]["fetched"] == 2


def test_uk_primary_pipeline_investegate_lse_pdf_persists_with_validation_gate(
    tmp_path, monkeypatch
):
    """UK primary refetch persists Investegate/LSE bodies that pass period/issuer validation."""
    monkeypatch.delenv("COMPANIES_HOUSE_API_KEY", raising=False)
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    index = {
        "ticker": "ITV.L",
        "company_name": "ITV plc",
        "filings": [
            {
                "id": "itv_fy",
                "source": "investegate_resolved",
                "headline": "ITV plc Full Year Results 2025",
                "published_at": "2026-03-05T00:00:00+00:00",
                "url": "https://www.investegate.co.uk/announcement/rns/itv--itv/fy/1",
                "period": "annual",
                "has_body": False,
                "body_path": None,
                "priority": 120,
            }
        ],
    }
    (filings_dir / "filings_index.json").write_text(json.dumps(index), encoding="utf-8")
    monkeypatch.setattr(
        "value_investor.research.filings.refresh_uk_filing_listings_into_index",
        lambda *args, **kwargs: {
            "added": 0,
            "added_interim": 0,
            "note": "unchanged",
        },
    )
    monkeypatch.setattr(
        "value_investor.research.filings.reconcile_filings_index_body_flags",
        lambda *args, **kwargs: {
            "restored": 0,
            "with_body_before": 0,
            "with_body_after": 0,
        },
    )
    annual_body = (
        "ITV plc full year results for the year ended 31 December 2025. "
        "Total revenue £3.5bn with final dividend of 5.0p per share." + ("x" * 220)
    )
    monkeypatch.setattr(
        "value_investor.research.filings.enrich_filing_rows",
        lambda rows, *, ticker, company_name: list(rows),
    )
    monkeypatch.setattr(
        "value_investor.research.filings.fetch_filing_body",
        lambda url: annual_body,
    )
    monkeypatch.setattr(
        "value_investor.research.filings._fetch_companies_house_body",
        lambda row: None,
    )
    result = refetch_uk_primary_filing_bodies(
        filings_dir,
        ticker="ITV.L",
        company_name="ITV plc",
        max_bodies=5,
    )
    assert result["fetched"] >= 1
    assert result["rns"]["investegate"]["fetched"] >= 1
    assert (filings_dir / "bodies" / "itv_fy.txt").exists()
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    assert saved["filings"][0]["has_body"] is True
    assert saved["filings"][0]["period"] == "annual"


def test_refetch_residual_filing_bodies_fetches_sec_edgar(tmp_path, monkeypatch):
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    sec_url = "https://www.sec.gov/Archives/edgar/data/123/000123456789012345/accession.htm"
    index = {
        "ticker": "HLN.L",
        "company_name": "Haleon plc",
        "filings": [
            {
                "id": "sec1",
                "source": "sec_edgar",
                "headline": "6-K: Tender offer",
                "published_at": "2026-01-15T00:00:00+00:00",
                "url": sec_url,
                "period": "other",
                "has_body": False,
                "body_path": None,
                "priority": 80,
            }
        ],
    }
    (filings_dir / "filings_index.json").write_text(json.dumps(index), encoding="utf-8")
    monkeypatch.setattr(
        "value_investor.research.filings.enrich_filing_rows",
        lambda filings, **kwargs: list(filings),
    )
    monkeypatch.setattr(
        "value_investor.research.filings.fetch_filing_body",
        lambda url: "SEC exhibit body " + ("x" * 220) if "sec.gov" in url else None,
    )
    result = refetch_residual_filing_bodies(
        filings_dir,
        ticker="HLN.L",
        company_name="Haleon plc",
        max_bodies=4,
    )
    assert result["attempted"] == 1
    assert result["fetched"] == 1
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    assert saved["filings"][0]["has_body"] is True


def test_refetch_residual_filing_bodies_validates_uk_rns_body(tmp_path, monkeypatch):
    """Residual sweep applies period/issuer validation for LSE RNS rows."""
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    lse_html = "https://docs.londonstockexchange.com/rns/itv/fy2025.html"
    index = {
        "ticker": "ITV.L",
        "company_name": "ITV plc",
        "filings": [
            {
                "id": "itv_residual",
                "source": "ticker_rns_api",
                "headline": "ITV plc Full Year Results 2025",
                "published_at": "2026-03-05T00:00:00+00:00",
                "url": lse_html,
                "period": "annual",
                "has_body": False,
                "body_path": None,
                "priority": 120,
            }
        ],
    }
    (filings_dir / "filings_index.json").write_text(json.dumps(index), encoding="utf-8")
    interim_body = (
        "ITV plc half year interim results for six months ended 30 June 2025. "
        "Advertising revenue down 3%." + ("x" * 220)
    )
    monkeypatch.setattr(
        "value_investor.research.filings.enrich_filing_rows",
        lambda filings, **kwargs: list(filings),
    )
    monkeypatch.setattr(
        "value_investor.research.filings.fetch_filing_body",
        lambda url: interim_body,
    )
    result = refetch_residual_filing_bodies(
        filings_dir,
        ticker="ITV.L",
        company_name="ITV plc",
        max_bodies=4,
    )
    assert result["attempted"] == 1
    assert result["fetched"] == 0
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    assert saved["filings"][0]["has_body"] is False
    assert not (filings_dir / "bodies" / "itv_residual.txt").exists()


def test_refetch_residual_filing_bodies_prunes_unfetchable_google_news(tmp_path, monkeypatch):
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    gnews_url = "https://news.google.com/rss/articles/CBMiW0FVX3lxTE1QVElPVGsx"
    index = {
        "ticker": "JD.L",
        "company_name": "JD Sports Fashion Plc",
        "filings": [
            {
                "id": "gn1",
                "source": "google_news_investegate",
                "headline": "JD Sports Fashion (JD.) Share Price - Investegate",
                "published_at": "2026-01-15T00:00:00+00:00",
                "url": gnews_url,
                "period": "other",
                "has_body": False,
                "body_path": None,
                "priority": 10,
            }
        ],
    }
    (filings_dir / "filings_index.json").write_text(json.dumps(index), encoding="utf-8")
    monkeypatch.setattr(
        "value_investor.research.filings.enrich_filing_rows",
        lambda filings, **kwargs: list(filings),
    )
    monkeypatch.setattr(
        "value_investor.research.filings.fetch_filing_body",
        lambda url: None,
    )
    result = refetch_residual_filing_bodies(
        filings_dir,
        ticker="JD.L",
        company_name="JD Sports Fashion Plc",
        max_bodies=4,
    )
    assert result["attempted"] == 1
    assert result["fetched"] == 0
    assert result["pruned_noise"] == 1
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    assert saved["filings"] == []


def test_refetch_residual_filing_bodies_prunes_share_price_headline_noise(tmp_path, monkeypatch):
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    index = {
        "ticker": "JD.L",
        "company_name": "JD Sports Fashion Plc",
        "filings": [
            {
                "id": "gn1",
                "source": "google_news_investegate",
                "headline": "JD Sports Fashion (JD.) Share Price - investegate.co.uk",
                "published_at": "2026-01-15T00:00:00+00:00",
                "url": "https://www.investegate.co.uk/announcement/rns/jd/share-price",
                "period": "other",
                "has_body": False,
                "body_path": None,
                "priority": 10,
            }
        ],
    }
    (filings_dir / "filings_index.json").write_text(json.dumps(index), encoding="utf-8")
    monkeypatch.setattr(
        "value_investor.research.filings.enrich_filing_rows",
        lambda filings, **kwargs: list(filings),
    )
    monkeypatch.setattr(
        "value_investor.research.filings.fetch_filing_body",
        lambda url: None,
    )
    result = refetch_residual_filing_bodies(
        filings_dir,
        ticker="JD.L",
        company_name="JD Sports Fashion Plc",
        max_bodies=4,
    )
    assert result["pruned_noise"] == 1
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    assert saved["filings"] == []


def test_refetch_residual_filing_bodies_intensive_prunes_after_failed_fetch(tmp_path, monkeypatch):
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    sec_url = "https://www.sec.gov/Archives/edgar/data/123/000123456789012345/accession.htm"
    index = {
        "ticker": "HLN.L",
        "company_name": "Haleon plc",
        "filings": [
            {
                "id": "sec1",
                "source": "sec_edgar",
                "headline": "6-K: Tender offer",
                "published_at": "2026-01-15T00:00:00+00:00",
                "url": sec_url,
                "period": "other",
                "has_body": False,
                "body_path": None,
                "priority": 80,
            }
        ],
    }
    (filings_dir / "filings_index.json").write_text(json.dumps(index), encoding="utf-8")
    monkeypatch.setattr(
        "value_investor.research.filings.enrich_filing_rows",
        lambda filings, **kwargs: list(filings),
    )
    monkeypatch.setattr(
        "value_investor.research.filings.fetch_filing_body",
        lambda url: None,
    )
    result = refetch_residual_filing_bodies(
        filings_dir,
        ticker="HLN.L",
        company_name="Haleon plc",
        max_bodies=4,
        prune_unfetchable_after_attempt=True,
    )
    assert result["attempted"] == 1
    assert result["fetched"] == 0
    assert result["pruned_unfetchable"] == 1
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    assert saved["filings"] == []


def test_refetch_residual_weekday_keeps_failed_sec_row(tmp_path, monkeypatch):
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    sec_url = "https://www.sec.gov/Archives/edgar/data/123/000123456789012345/accession.htm"
    index = {
        "ticker": "HLN.L",
        "company_name": "Haleon plc",
        "filings": [
            {
                "id": "sec1",
                "source": "sec_edgar",
                "headline": "6-K: Tender offer",
                "published_at": "2026-01-15T00:00:00+00:00",
                "url": sec_url,
                "period": "other",
                "has_body": False,
                "body_path": None,
                "priority": 80,
            }
        ],
    }
    (filings_dir / "filings_index.json").write_text(json.dumps(index), encoding="utf-8")
    monkeypatch.setattr(
        "value_investor.research.filings.enrich_filing_rows",
        lambda filings, **kwargs: list(filings),
    )
    monkeypatch.setattr(
        "value_investor.research.filings.fetch_filing_body",
        lambda url: None,
    )
    result = refetch_residual_filing_bodies(
        filings_dir,
        ticker="HLN.L",
        company_name="Haleon plc",
        max_bodies=4,
        prune_unfetchable_after_attempt=False,
    )
    assert result["attempted"] == 1
    assert result["pruned_unfetchable"] == 0
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    assert len(saved["filings"]) == 1


def test_compose_pdf_body_text_splices_late_cash_flow_and_notes():
    """Regression: depth extract must reach consolidated cash-flow and note sections."""
    early = "Chief Executive Review and strategic outlook " * 900
    cash_flow_page = (
        "CONSOLIDATED STATEMENT OF CASH FLOW\n"
        "Cash generated from operations 90.8\n"
        "Purchase of property, plant and equipment (65.6)\n"
        "Free cash flow before dividends 25.2"
    )
    exceptional_page = (
        "NOTE 5 Exceptional items\n"
        "Restructuring costs 45\n"
        "Legal settlement 72\n"
        "Total exceptional charge 117"
    )
    segment_page = (
        "SEGMENT INFORMATION\n"
        "UK revenue 800\n"
        "US revenue 400\n"
        "RELATED PARTY TRANSACTIONS\n"
        "Sales to associate 12\n"
        "Purchases from joint venture 3"
    )
    borrowings_page = (
        "NOTE 12 Borrowings\n"
        "Bank loans 450\n"
        "Revolving credit facility 120\n"
        "FINANCIAL COVENANTS net debt to EBITDA must remain below 3.5x"
    )
    pages = [early[:3500]] * 10 + [cash_flow_page, exceptional_page, borrowings_page, segment_page]

    text = _compose_pdf_body_text(pages)
    assert text is not None
    assert "Chief Executive Review" in text
    assert "CONSOLIDATED STATEMENT OF CASH FLOW" in text
    assert "Cash generated from operations 90.8" in text
    assert "NOTE 5 Exceptional items" in text
    assert "Legal settlement 72" in text
    assert "NOTE 12 Borrowings" in text
    assert "Revolving credit facility 120" in text
    assert "FINANCIAL COVENANTS" in text
    assert "SEGMENT INFORMATION" in text
    assert "RELATED PARTY TRANSACTIONS" in text
    assert "Sales to associate 12" in text


def test_fetch_filing_body_pdf_splices_late_borrowings_pension_and_segment(monkeypatch):
    """Regression: PDF fetch must reach borrowings, pension, covenant, and segment notes."""
    early = "Strategic report and chairman's statement " * 900
    notes_tail = (
        " NOTE 12 Borrowings bank loans 450 revolving credit facility 120 "
        " NOTE 24 Defined benefit pension scheme deficit 85 "
        " FINANCIAL COVENANTS net debt to EBITDA 3.5x headroom adequate "
        " SEGMENT INFORMATION UK revenue 800 US revenue 400"
    )
    full_pdf_text = early[:3500] + notes_tail

    monkeypatch.setattr(
        "value_investor.research.filings._http_get",
        lambda url, headers=None, timeout=60: b"%PDF-fake",
    )
    monkeypatch.setattr(
        "value_investor.research.filings._extract_filing_document_text",
        lambda raw, content_type: _compose_filing_body_with_depth_sections(full_pdf_text),
    )
    text = fetch_filing_body("https://example.com/accounts.pdf")
    assert text is not None
    assert "Strategic report" in text
    assert "NOTE 12 Borrowings" in text
    assert "Defined benefit pension" in text
    assert "FINANCIAL COVENANTS" in text
    assert "SEGMENT INFORMATION" in text


def test_extract_filing_document_text_ocr_applies_depth_sections(monkeypatch):
    early = "Cover page and contents " * 1200
    tail = (
        " CONSOLIDATED STATEMENT OF CASH FLOW operating activities 90.8 "
        " NOTE 18 Borrowings term loan 200"
    )
    ocr_full = early + tail
    monkeypatch.setattr(
        "value_investor.research.filings._extract_pdf_text",
        lambda raw: None,
    )
    monkeypatch.setattr(
        "value_investor.research.filings._ocr_pdf_text",
        lambda raw: ocr_full,
    )
    text = _extract_filing_document_text(b"%PDF-1.4", "application/pdf")
    assert text is not None
    assert "CONSOLIDATED STATEMENT OF CASH FLOW" in text
    assert "NOTE 18 Borrowings" in text


def test_extract_filing_document_text_ocr_upgrades_shallow_pypdf_extract(monkeypatch):
    """Image-only CH PDFs that yield CEO-only pypdf text should fall through to OCR depth."""
    shallow = (
        "Strategic report and chairman's statement for the year ended 31 December 2025. "
        "Revenue increased and the board recommends a final dividend." + (" overview " * 80)
    )
    ocr_full = shallow + (
        " CONSOLIDATED STATEMENT OF CASH FLOW operating activities 90.8 "
        " Defined benefit pension scheme obligations 45.2 "
        " NOTE 18 Borrowings covenant compliance maintained"
    )
    monkeypatch.setattr(
        "value_investor.research.filings._extract_pdf_text",
        lambda raw: shallow,
    )
    monkeypatch.setattr(
        "value_investor.research.filings._extract_pdf_text_fitz",
        lambda raw: None,
    )
    monkeypatch.setattr(
        "value_investor.research.filings._ocr_pdf_text",
        lambda raw: ocr_full,
    )
    text = _extract_filing_document_text(b"%PDF-1.4", "application/pdf")
    assert text is not None
    assert "CONSOLIDATED STATEMENT OF CASH FLOW" in text
    assert "Defined benefit pension" in text
    assert "Borrowings covenant" in text


def test_extract_pdf_depth_sections_skips_lead_window():
    lead = "Strategic report narrative " * 1200
    tail = (
        "CONSOLIDATED CASH FLOW STATEMENT operating activities 123 "
        "EXCEPTIONAL ITEMS restructuring 45 "
        "SEGMENT INFORMATION UK revenue 800"
    )
    full = lead + tail
    lead_limit = min(28_000, len(full))
    sections = _extract_pdf_depth_sections(full, skip_before=lead_limit)
    joined = "\n".join(sections)
    assert "CONSOLIDATED CASH FLOW STATEMENT" in joined
    assert "EXCEPTIONAL ITEMS" in joined
    assert "SEGMENT INFORMATION" in joined
    assert lead[:500] not in joined


def test_fetch_filing_body_routes_companies_house_document_api(monkeypatch):
    monkeypatch.setattr(
        "value_investor.research.filings._fetch_companies_house_body",
        lambda row: "A" * 220 + " pension covenant going concern",
    )
    url = "https://document-api.company-information.service.gov.uk/document/abc123"
    text = fetch_filing_body(url)
    assert text is not None
    assert "pension covenant" in text


def test_refetch_companies_house_filing_bodies_pdf_extract(tmp_path, monkeypatch):
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    ch_url = "https://document-api.company-information.service.gov.uk/document/ch1"
    index = {
        "filings": [
            {
                "id": "ch_row_1",
                "source": "companies_house",
                "headline": "Companies House accounts — full",
                "url": ch_url,
                "document_metadata_url": ch_url,
                "period": "annual",
                "has_body": False,
                "body_path": None,
                "priority": 140,
            },
            {
                "id": "rns_row_1",
                "source": "investegate_direct",
                "headline": "Trading update",
                "url": "https://www.investegate.co.uk/announcement/rns/x/trading/1",
                "period": "other",
                "has_body": False,
                "body_path": None,
                "priority": 90,
            },
        ]
    }
    (filings_dir / "filings_index.json").write_text(json.dumps(index), encoding="utf-8")
    body_text = "A" * 220 + " statutory accounts pension going concern covenant"
    monkeypatch.setattr(
        "value_investor.research.filings._fetch_companies_house_body",
        lambda row: body_text,
    )
    result = refetch_companies_house_filing_bodies(filings_dir, max_bodies=5)
    assert result["attempted"] == 1
    assert result["fetched"] == 1
    assert result["with_body_after"] == 1
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    assert saved["filings"][0]["has_body"] is True
    assert (filings_dir / "bodies" / "ch_row_1.txt").exists()
    assert saved["filings"][1]["has_body"] is False


def test_uk_rns_bodies_empty_or_thin_detects_missing_statutory(tmp_path):
    filings_dir = tmp_path / "filings"
    bodies_dir = filings_dir / "bodies"
    bodies_dir.mkdir(parents=True)
    filings = [
        {
            "id": "rns_trading",
            "source": "investegate_direct",
            "headline": "Trading update",
            "period": "trading_update",
            "has_body": False,
        },
        {
            "id": "rns_annual",
            "source": "investegate_direct",
            "headline": "Preliminary results for the year ended 31 Dec 2025",
            "period": "annual",
            "has_body": False,
        },
    ]
    assert uk_rns_bodies_empty_or_thin(filings, bodies_dir=bodies_dir) is True


def test_supplement_companies_house_pdf_bodies_when_rns_thin_stores_pdf_extract(
    tmp_path, monkeypatch
):
    """eng-20261025-02: document-api PDF extract lands under filings/bodies/ when RNS is empty."""
    filings_dir = tmp_path / "filings"
    bodies_dir = filings_dir / "bodies"
    bodies_dir.mkdir(parents=True)
    ch_url = "https://document-api.company-information.service.gov.uk/document/ch-pdf"
    index = {
        "filings": [
            {
                "id": "rns_stub",
                "source": "ticker_rns_api",
                "headline": "Transaction in own shares",
                "period": "other",
                "has_body": False,
            },
            {
                "id": "ch_annual",
                "source": "companies_house",
                "headline": "Companies House accounts — group",
                "url": ch_url,
                "document_metadata_url": ch_url,
                "period": "annual",
                "has_body": False,
                "priority": 140,
            },
        ]
    }
    (filings_dir / "filings_index.json").write_text(json.dumps(index), encoding="utf-8")
    pdf_body = "A" * 220 + " statutory accounts pension borrowings covenant going concern"
    monkeypatch.setattr(
        "value_investor.research.companies_house.fetch_filings_companies_house",
        lambda **kwargs: [],
    )
    monkeypatch.setattr(
        "value_investor.research.filings._fetch_companies_house_body",
        lambda row: pdf_body,
    )
    result = supplement_companies_house_pdf_bodies_when_rns_thin(
        filings_dir,
        ticker="BT-A.L",
        company_name="BT Group plc",
        max_bodies=3,
    )
    assert result.get("skipped") is False
    assert result["fetched"] == 1
    assert (bodies_dir / "ch_annual.txt").read_text(encoding="utf-8") == pdf_body
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    ch_row = next(row for row in saved["filings"] if row["id"] == "ch_annual")
    assert ch_row["has_body"] is True
    assert "bodies/ch_annual.txt" in str(ch_row["body_path"])


def test_supplement_companies_house_pdf_skips_when_rns_statutory_bodied(tmp_path):
    filings_dir = tmp_path / "filings"
    bodies_dir = filings_dir / "bodies"
    bodies_dir.mkdir(parents=True)
    filler = "X" * 250 + " full year results revenue operating profit"
    rns_paths = {
        "rns_fy": bodies_dir / "rns_fy.txt",
        "rns_h1": bodies_dir / "rns_h1.txt",
        "rns_tu": bodies_dir / "rns_tu.txt",
    }
    for path in rns_paths.values():
        path.write_text(filler, encoding="utf-8")
    index = {
        "filings": [
            {
                "id": "rns_fy",
                "source": "investegate_direct",
                "headline": "Full year results for the year ended 31 March 2026",
                "period": "annual",
                "has_body": True,
                "body_path": str(rns_paths["rns_fy"]),
            },
            {
                "id": "rns_h1",
                "source": "investegate_direct",
                "headline": "Half year results for the six months ended 30 Sep 2025",
                "period": "interim",
                "has_body": True,
                "body_path": str(rns_paths["rns_h1"]),
            },
            {
                "id": "rns_tu",
                "source": "ticker_rns_api",
                "headline": "Q1 trading update",
                "period": "trading_update",
                "has_body": True,
                "body_path": str(rns_paths["rns_tu"]),
            },
            {
                "id": "ch_annual",
                "source": "companies_house",
                "headline": "Companies House accounts — group",
                "url": "https://document-api.company-information.service.gov.uk/document/x",
                "period": "annual",
                "has_body": False,
            },
        ]
    }
    (filings_dir / "filings_index.json").write_text(json.dumps(index), encoding="utf-8")
    result = supplement_companies_house_pdf_bodies_when_rns_thin(
        filings_dir,
        ticker="BT-A.L",
        company_name="BT Group plc",
    )
    assert result.get("skipped") is True
    assert result["note"] == "rns_bodies_sufficient"


def test_refetch_companies_house_filing_bodies_retries_stale_has_body(tmp_path, monkeypatch):
    """Regression: re-fetch when index marks has_body but on-disk text is missing."""
    filings_dir = tmp_path / "filings"
    bodies_dir = filings_dir / "bodies"
    bodies_dir.mkdir(parents=True)
    ch_url = "https://document-api.company-information.service.gov.uk/document/ch-stale"
    index = {
        "filings": [
            {
                "id": "ch_stale",
                "source": "companies_house",
                "headline": "Companies House accounts — group",
                "url": ch_url,
                "document_metadata_url": ch_url,
                "period": "annual",
                "has_body": True,
                "body_path": str(bodies_dir / "ch_stale.txt"),
                "priority": 140,
            }
        ]
    }
    (filings_dir / "filings_index.json").write_text(json.dumps(index), encoding="utf-8")
    body_text = "A" * 220 + " statutory accounts pension going concern covenant"
    monkeypatch.setattr(
        "value_investor.research.filings._fetch_companies_house_body",
        lambda row: body_text,
    )
    result = refetch_companies_house_filing_bodies(filings_dir, max_bodies=3)
    assert result["attempted"] == 1
    assert result["fetched"] == 1
    assert (bodies_dir / "ch_stale.txt").read_text(encoding="utf-8") == body_text


def test_refetch_companies_house_filing_bodies_retry_log_when_fetch_recovers(tmp_path, monkeypatch):
    """eng-20261221-01: CH refetch records retry_log when document-api fetch succeeds on retry."""
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    ch_url = "https://document-api.company-information.service.gov.uk/document/retry1"
    row_id = "ch_retry_row"
    (filings_dir / "filings_index.json").write_text(
        json.dumps(
            {
                "filings": [
                    {
                        "id": row_id,
                        "source": "companies_house",
                        "headline": "Companies House accounts — group",
                        "url": ch_url,
                        "document_metadata_url": ch_url,
                        "period": "annual",
                        "has_body": False,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    attempts = {"count": 0}
    body_text = "A" * 220 + " pension borrowings covenant going concern cash flow"

    def fake_body(_row):
        attempts["count"] += 1
        return body_text if attempts["count"] >= 2 else None

    monkeypatch.setattr(
        "value_investor.research.filings._fetch_companies_house_body",
        fake_body,
    )
    result = refetch_companies_house_filing_bodies(filings_dir, max_bodies=1, max_retries=1)
    assert result["fetched"] == 1
    assert result["retries_used"] == 1
    assert any(entry["outcome"] == "retry" for entry in result["retry_log"])
    assert any(entry["outcome"] == "fetched" for entry in result["retry_log"])
    assert result["zero_success_alert"] is False


def test_refetch_companies_house_filing_bodies_zero_success_alert_listed_retry(
    tmp_path, monkeypatch
):
    """eng-20261221-01: zero bodies triggers listed-accounts pipeline with retry metrics."""
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    ch_url = "https://document-api.company-information.service.gov.uk/document/zero"
    (filings_dir / "filings_index.json").write_text(
        json.dumps(
            {
                "filings": [
                    {
                        "id": "ch_zero",
                        "source": "companies_house",
                        "headline": "Companies House accounts",
                        "url": ch_url,
                        "document_metadata_url": ch_url,
                        "period": "annual",
                        "has_body": False,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "value_investor.research.filings._fetch_companies_house_body",
        lambda _row: None,
    )
    body_text = "B" * 220 + " consolidated income statement pension going concern"
    monkeypatch.setattr(
        "value_investor.research.companies_house.fetch_uk_listed_ch_filed_accounts_pdf_body",
        lambda **kwargs: {
            "skipped": False,
            "body": body_text,
            "filing_id": "ch_00006400_txlisted",
            "document_metadata_url": ch_url,
            "note": "fetch_uk_listed_ch_filed_accounts_pdf_body",
        },
    )
    monkeypatch.setattr(
        "value_investor.research.companies_house.fetch_filings_companies_house",
        lambda **kwargs: [],
    )
    result = refetch_companies_house_filing_bodies(
        filings_dir,
        ticker="AEP.L",
        company_name="Anglo-Eastern Plantations",
        max_bodies=1,
        max_retries=0,
    )
    assert result["zero_success_alert"] is False
    assert result["fetched"] == 1
    assert result["with_body_after"] == 1
    assert "zero_body_listed_retry" in result
    assert (filings_dir / "bodies" / "ch_zero.txt").exists()


def test_refetch_companies_house_filing_bodies_multi_indexed_rows(tmp_path, monkeypatch):
    """Regression: MER.L-style index with several CH rows and zero bodies."""
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    ch_url = "https://document-api.company-information.service.gov.uk/document/ch"
    rows = [
        {
            "id": f"ch_row_{idx}",
            "source": "companies_house",
            "headline": f"Companies House accounts — group {idx}",
            "url": f"{ch_url}{idx}",
            "document_metadata_url": f"{ch_url}{idx}",
            "period": "annual",
            "has_body": False,
            "body_path": None,
            "priority": 140,
        }
        for idx in range(5)
    ]
    (filings_dir / "filings_index.json").write_text(
        json.dumps({"ticker": "MER.L", "filings": rows, "summary": {"total": 5, "with_body": 0}}),
        encoding="utf-8",
    )

    def _fake_ch_body(row: dict) -> str:
        row_id = str(row.get("id") or "")
        return "A" * 220 + f" consolidated income pension covenant going concern unique-{row_id}"

    monkeypatch.setattr(
        "value_investor.research.filings._fetch_companies_house_body",
        _fake_ch_body,
    )
    result = refetch_companies_house_filing_bodies(filings_dir, max_bodies=2)
    assert result["attempted"] == 5
    assert result["fetched"] == 2
    assert result["with_body_after"] == 2
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    assert sum(1 for row in saved["filings"] if row.get("has_body")) == 2


def test_classify_filing_entity_type_ch_small_not_consolidated():
    """SME / parent-only CH forms must not inherit the consolidated entity tag."""
    assert (
        classify_filing_entity_type(
            {
                "source": "companies_house",
                "headline": "Companies House accounts — accounts-with-accounts-type-small",
                "summary": "accounts-with-accounts-type-small",
                "category": "accounts",
            }
        )
        == "other"
    )
    assert (
        classify_filing_entity_type(
            {
                "source": "companies_house",
                "headline": "Companies House accounts — accounts-with-accounts-type-micro-entity",
                "summary": "accounts-with-accounts-type-micro-entity",
                "category": "accounts",
            }
        )
        == "other"
    )


def test_refetch_companies_house_filing_bodies_prefers_current_group(tmp_path, monkeypatch):
    """MEGP-style budget: prefer current-period group accounts over old parent/SME forms."""
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    ch_url = "https://document-api.company-information.service.gov.uk/document/ch"
    rows = [
        {
            "id": "ch_old_small",
            "source": "companies_house",
            "headline": "Companies House accounts — accounts-with-accounts-type-small",
            "summary": "accounts-with-accounts-type-small",
            "url": f"{ch_url}-small",
            "document_metadata_url": f"{ch_url}-small",
            "published_at": "2019-05-01T00:00:00+00:00",
            "has_body": False,
            "body_path": None,
            "priority": 140,
        },
        {
            "id": "ch_parent_interim",
            "source": "companies_house",
            "headline": "Companies House accounts — accounts-with-accounts-type-interim",
            "summary": "accounts-with-accounts-type-interim",
            "url": f"{ch_url}-interim",
            "document_metadata_url": f"{ch_url}-interim",
            "published_at": "2024-11-01T00:00:00+00:00",
            "has_body": False,
            "body_path": None,
            "priority": 140,
        },
        {
            "id": "ch_group_current",
            "source": "companies_house",
            "headline": "Companies House accounts — accounts-with-accounts-type-group",
            "summary": "accounts-with-accounts-type-group",
            "url": f"{ch_url}-group",
            "document_metadata_url": f"{ch_url}-group",
            "published_at": "2025-06-15T00:00:00+00:00",
            "has_body": False,
            "body_path": None,
            "priority": 140,
        },
    ]
    (filings_dir / "filings_index.json").write_text(
        json.dumps(
            {
                "ticker": "MEGP.L",
                "filings": rows,
                "summary": {"total": 3, "with_body": 0},
            }
        ),
        encoding="utf-8",
    )
    fetched_ids: list[str] = []

    def _fake_fetch(row: dict) -> str:
        fetched_ids.append(str(row.get("id") or ""))
        return "A" * 220 + " consolidated income pension covenant going concern"

    monkeypatch.setattr(
        "value_investor.research.filings._fetch_companies_house_body",
        _fake_fetch,
    )
    result = refetch_companies_house_filing_bodies(filings_dir, max_bodies=1)
    assert result["attempted"] == 3
    assert result["fetched"] == 1
    assert fetched_ids == ["ch_group_current"]
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    by_id = {row["id"]: row for row in saved["filings"]}
    assert by_id["ch_group_current"]["has_body"] is True
    assert by_id["ch_old_small"]["has_body"] is False
    assert by_id["ch_parent_interim"]["has_body"] is False
    assert by_id["ch_group_current"].get("entity_type") == "consolidated"
    assert by_id["ch_old_small"].get("entity_type") == "other"


def test_refetch_companies_house_filing_bodies_rejects_duplicate_body_hash(tmp_path, monkeypatch):
    """CH refetch must not attach the same extract to a second indexed row (hash dedup)."""

    filings_dir = tmp_path / "filings"
    bodies_dir = filings_dir / "bodies"
    bodies_dir.mkdir(parents=True)
    ch_url = "https://document-api.company-information.service.gov.uk/document/ch-dup"
    shared_body = (
        "ME Group International plc consolidated income statement pension covenant going concern "
        "borrowings segment information related party transactions notes to the financial statements."
        + ("x" * 220)
    )
    content_hash = _ir_body_content_hash(shared_body)
    primary_path = bodies_dir / "ch_primary.txt"
    primary_path.write_text(shared_body, encoding="utf-8")
    rows = [
        {
            "id": "ch_primary",
            "source": "companies_house",
            "headline": "Companies House accounts — accounts-with-accounts-type-group",
            "summary": "accounts-with-accounts-type-group",
            "url": f"{ch_url}-primary",
            "document_metadata_url": f"{ch_url}-primary",
            "published_at": "2025-06-15T00:00:00+00:00",
            "period": "annual",
            "has_body": True,
            "body_path": str(primary_path),
            "body_content_hash": content_hash,
            "priority": 140,
        },
        {
            "id": "ch_duplicate_candidate",
            "source": "companies_house",
            "headline": "Companies House accounts — accounts-with-accounts-type-group",
            "summary": "accounts-with-accounts-type-group",
            "url": f"{ch_url}-dup",
            "document_metadata_url": f"{ch_url}-dup",
            "published_at": "2025-05-01T00:00:00+00:00",
            "has_body": False,
            "body_path": None,
            "priority": 140,
        },
    ]
    (filings_dir / "filings_index.json").write_text(
        json.dumps({"ticker": "MEGP.L", "filings": rows, "summary": {"total": 2, "with_body": 1}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "value_investor.research.filings._fetch_companies_house_body",
        lambda _row: shared_body,
    )
    result = refetch_companies_house_filing_bodies(filings_dir, max_bodies=5)
    assert result["attempted"] == 1
    assert result["fetched"] == 0
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    dup_row = next(r for r in saved["filings"] if r["id"] == "ch_duplicate_candidate")
    assert dup_row["has_body"] is False
    assert not (bodies_dir / "ch_duplicate_candidate.txt").exists()


def test_refetch_ir_allowlist_filing_bodies_prefers_unfilled_period(tmp_path, monkeypatch):
    """IR refetch budget prefers missing interim when annual period already has a body."""
    import hashlib

    allowlist_path = tmp_path / "ir_urls.json"
    annual_url = "https://example.com/hik-fy2025-annual-report.pdf"
    interim_url = "https://example.com/hik-h1-2026-interim-results.pdf"
    spare_annual_url = "https://example.com/hik-fy2024-annual-report.pdf"
    allowlist_path.write_text(
        json.dumps({"urls": {"HIK.L": [annual_url, interim_url, spare_annual_url]}}),
        encoding="utf-8",
    )

    def _ir_id(url: str) -> str:
        return f"ir_{hashlib.sha256(url.encode()).hexdigest()[:16]}"

    filings_dir = tmp_path / "filings"
    bodies_dir = filings_dir / "bodies"
    bodies_dir.mkdir(parents=True)
    annual_body = (
        "Hikma Pharmaceuticals PLC full year results for the year ended 31 December 2025. "
        "Core revenue and adjusted operating profit increased across injectables and generics."
        + ("x" * 220)
    )
    annual_path = bodies_dir / f"{_ir_id(annual_url)}.txt"
    annual_path.write_text(annual_body, encoding="utf-8")
    filings = [
        {
            "id": _ir_id(annual_url),
            "source": "ir_allowlist",
            "headline": "IR allowlist document — hik-fy2025-annual-report.pdf",
            "url": annual_url,
            "period": "annual",
            "published_at": "2026-03-01T00:00:00+00:00",
            "has_body": True,
            "body_path": str(annual_path),
            "body_content_hash": _ir_body_content_hash(annual_body),
            "priority": 140,
        },
        {
            "id": _ir_id(interim_url),
            "source": "ir_allowlist",
            "headline": "IR allowlist document — hik-h1-2026-interim-results.pdf",
            "url": interim_url,
            "period": "interim",
            "published_at": "2026-08-01T00:00:00+00:00",
            "has_body": False,
            "body_path": None,
            "priority": 130,
        },
        {
            "id": _ir_id(spare_annual_url),
            "source": "ir_allowlist",
            "headline": "IR allowlist document — hik-fy2024-annual-report.pdf",
            "url": spare_annual_url,
            "period": "annual",
            "published_at": "2025-03-01T00:00:00+00:00",
            "has_body": False,
            "body_path": None,
            "priority": 120,
        },
    ]
    (filings_dir / "filings_index.json").write_text(
        json.dumps({"ticker": "HIK.L", "filings": filings}),
        encoding="utf-8",
    )
    fetched_ids: list[str] = []

    def _fake_ir_fetch(row, **kwargs):
        fetched_ids.append(str(row.get("id") or ""))
        return (
            "Hikma Pharmaceuticals PLC half year interim results for six months ended June 2026. "
            "Revenue grew across injectables with adjusted operating profit up." + ("x" * 220),
            "pdf",
        )

    monkeypatch.setattr(
        "value_investor.research.filings.load_ir_url_allowlist",
        lambda path=None: {
            "HIK.L": [annual_url, interim_url, spare_annual_url],
        },
    )
    monkeypatch.setattr(
        "value_investor.research.filings._fetch_ir_allowlist_body",
        _fake_ir_fetch,
    )
    monkeypatch.setattr(
        "value_investor.research.filings.fetch_filings_investegate_company",
        lambda **kwargs: [],
    )
    result = refetch_ir_allowlist_filing_bodies(
        filings_dir,
        "HIK.L",
        company_name="Hikma Pharmaceuticals PLC",
        max_bodies=1,
        allowlist_path=allowlist_path,
    )
    assert result["fetched"] == 1
    assert fetched_ids == [_ir_id(interim_url)]


def test_eng_20261101_03_refetch_megp_presentation_when_interim_rns_has_body(tmp_path, monkeypatch):
    """MEGP.L H1 RNS body must not block H1 results-presentation refetch (eng-20261101-03)."""
    import hashlib

    from value_investor.research.filings import refetch_ir_allowlist_filing_bodies

    rns_url = (
        "https://me-group.com/wp-content/uploads/2026/07/"
        "260713-ME-Group-2026-Interim-Results-RNS-FINAL.pdf"
    )
    pres_url = (
        "https://me-group.com/wp-content/uploads/2026/07/"
        "260713-ME-Group-2026-Interim-Results-Presentation.pdf"
    )
    allowlist_path = tmp_path / "ir_urls.json"
    allowlist_path.write_text(
        json.dumps({"urls": {"MEGP.L": [rns_url, pres_url]}}),
        encoding="utf-8",
    )

    def _ir_id(url: str) -> str:
        return f"ir_{hashlib.sha256(url.encode()).hexdigest()[:16]}"

    filings_dir = tmp_path / "filings"
    bodies_dir = filings_dir / "bodies"
    bodies_dir.mkdir(parents=True)
    rns_body = (
        "ME Group International plc interim results for six months ended 30 April 2026. "
        "Profit before tax decreased. Proposed interim dividend of 3.60 pence per share."
        + ("x" * 220)
    )
    rns_path = bodies_dir / f"{_ir_id(rns_url)}.txt"
    rns_path.write_text(rns_body, encoding="utf-8")
    filings = [
        {
            "id": _ir_id(rns_url),
            "source": "ir_allowlist",
            "headline": "IR allowlist document — 260713-ME-Group-2026-Interim-Results-RNS-FINAL.pdf",
            "url": rns_url,
            "period": "interim",
            "has_body": True,
            "body_path": str(rns_path),
            "body_content_hash": _ir_body_content_hash(rns_body),
            "priority": 130,
        },
        {
            "id": _ir_id(pres_url),
            "source": "ir_allowlist",
            "headline": "IR allowlist document — 260713-ME-Group-2026-Interim-Results-Presentation.pdf",
            "url": pres_url,
            "period": "interim",
            "has_body": False,
            "body_path": None,
            "priority": 125,
        },
    ]
    (filings_dir / "filings_index.json").write_text(
        json.dumps({"ticker": "MEGP.L", "filings": filings}),
        encoding="utf-8",
    )
    fetched_ids: list[str] = []

    def _fake_ir_fetch(row, **kwargs):
        fetched_ids.append(str(row.get("id") or ""))
        return (
            "ME Group International plc Interim Results H1 2026\nCore Business Activity\n"
            "Integrated biometric photo identification solutions\n"
            "£82.7m\n£77.6m\nVENDING REVENUE1\n"
            "Proposed interim dividend of 3.6 pence per share\n" + ("detail " * 400),
            "pdf",
        )

    monkeypatch.setattr(
        "value_investor.research.filings.load_ir_url_allowlist",
        lambda path=None: {"MEGP.L": [rns_url, pres_url]},
    )
    monkeypatch.setattr(
        "value_investor.research.filings._fetch_ir_allowlist_body",
        _fake_ir_fetch,
    )
    monkeypatch.setattr(
        "value_investor.research.filings.fetch_filings_investegate_company",
        lambda **kwargs: [],
    )
    result = refetch_ir_allowlist_filing_bodies(
        filings_dir,
        "MEGP.L",
        company_name="ME Group International plc",
        max_bodies=1,
        allowlist_path=allowlist_path,
    )
    assert result["fetched"] == 1
    assert fetched_ids == [_ir_id(pres_url)]


def test_eng_20261101_03_refetch_ir_presentation_sources_hik_interim_deck(
    tmp_path: Path, monkeypatch
):
    """HIK.L interim results-presentation refetch writes segment/dividend ir_presentation_metrics."""
    h1_url = (
        "https://www.hikma.com/media/5nyls5gx/"
        "hikma-2025-interim-results-presentation-07-aug-2025.pdf"
    )
    sample_body = (
        "Hikma Pharmaceuticals plc H1 2025 interim results presentation\n"
        "Injectables Branded Hikma Rx\n"
        "1H24 1H25 segment revenue\n"
        "683 437 522\n"
        "Operating cash flow 198 161 USD millions\n"
        "Proposed interim dividend of 36 cents per share\n" + ("detail " * 400)
    )
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    sources_dir = tmp_path / "sources"
    sources_dir.mkdir()
    (filings_dir / "filings_index.json").write_text(
        json.dumps({"filings": [], "summary": {}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "value_investor.research.filings.load_ir_url_allowlist",
        lambda path=None: {"HIK.L": [h1_url]},
    )
    monkeypatch.setattr(
        "value_investor.research.filings.fetch_filing_body",
        lambda url: sample_body if url == h1_url else None,
    )
    result = refetch_ir_presentation_sources(
        filings_dir,
        ticker="HIK.L",
        company_name="Hikma Pharmaceuticals PLC",
        sources_dir=sources_dir,
        max_bodies=1,
    )
    assert result["note"] == "refetch_ir_presentation_sources"
    assert result["fetched"] >= 1
    summary = result["ir_presentation_metrics"]
    assert summary["mandatory"] is True
    assert (
        summary["dividend_policy_count"] >= 1
        or summary["segment_split_count"] >= 1
        or summary["bridge_count"] >= 1
    )
    saved = json.loads((sources_dir / "ir_presentation_metrics.json").read_text(encoding="utf-8"))
    assert saved["dividend_policy_count"] >= 1
    assert saved["dividend_policy"][0].get("interim_dividend_cents") == 36.0


def test_eng_20261110_03_gap_fill_ir_wrapper_delegates_presentation_pipeline(
    monkeypatch, tmp_path: Path
):
    """eng-20261110-03: gap_fill_sources IR wrapper forwards sources_dir to presentation refetch."""
    from value_investor.research.gap_fill_sources import refetch_ir_allowlist_filing_bodies

    captured: dict[str, object] = {}

    def _fake_presentation(filings_dir, ticker, **kwargs):
        captured["ticker"] = ticker
        captured["sources_dir"] = kwargs.get("sources_dir")
        return {
            "fetched": 0,
            "note": "refetch_ir_presentation_sources",
            "ir_presentation_metrics": {"bridge_count": 0, "mandatory": True},
        }

    monkeypatch.setattr(
        "value_investor.research.gap_fill_sources.refetch_ir_presentation_sources",
        _fake_presentation,
    )
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    refetch_ir_allowlist_filing_bodies(
        filings_dir,
        "MEGP.L",
        company_name="ME Group International plc",
        sources_dir=tmp_path,
    )
    assert captured["ticker"] == "MEGP.L"
    assert captured["sources_dir"] == tmp_path


def test_fetch_document_bytes_skips_partial_download(monkeypatch):
    from value_investor.research.companies_house import MIME_PDF, MIME_XHTML, fetch_document_bytes

    meta = {
        "links": {"document": "/document/partial/content"},
        "resources": {
            MIME_PDF: {"content_length": 10_000},
            MIME_XHTML: {"content_length": 500},
        },
    }
    calls: list[str] = []

    def fake_get(url, *, api_key, accept="application/json", timeout=60.0, retries=2):
        if url.endswith("/document/partial"):
            return json.dumps(meta).encode("utf-8")
        calls.append(accept)
        if accept == MIME_PDF:
            return b"%PDF-" + (b"x" * 100)
        return b"<html>pension borrowings covenant going concern cash flow " + (b"y" * 300)

    monkeypatch.setattr("value_investor.research.companies_house._ch_get", fake_get)
    monkeypatch.setattr(
        "value_investor.research.companies_house.time.sleep", lambda *_a, **_k: None
    )
    fetched = fetch_document_bytes(
        "https://document-api.company-information.service.gov.uk/document/partial",
        api_key="test-key",
    )
    assert fetched is not None
    assert fetched[1] == MIME_XHTML
    assert MIME_PDF in calls
    assert MIME_XHTML in calls


def test_fetch_document_bytes_attempts_oversized_pdf_when_only_format(monkeypatch):
    """Regression: do not skip PDF when it is the only available CH format."""
    from value_investor.research.companies_house import (
        MIME_PDF,
        fetch_document_bytes,
    )

    meta = {
        "links": {"document": "/document/vct-only/content"},
        "resources": {MIME_PDF: {"content_length": 95_000_000}},
    }
    calls: list[str] = []

    def fake_get(url, *, api_key, accept="application/json", timeout=60.0, retries=2):
        if url.endswith("/document/vct-only"):
            return json.dumps(meta).encode("utf-8")
        calls.append(accept)
        return b"%PDF-1.4 oversized statutory accounts"

    monkeypatch.setattr("value_investor.research.companies_house._ch_get", fake_get)
    monkeypatch.setattr(
        "value_investor.research.companies_house.time.sleep", lambda *_a, **_k: None
    )
    fetched = fetch_document_bytes(
        "https://document-api.company-information.service.gov.uk/document/vct-only",
        api_key="test-key",
    )
    assert fetched is not None
    assert fetched[1] == MIME_PDF
    assert MIME_PDF in calls


_VCT_IXBRL_FIXTURE_HTML = (
    b'<html xmlns:ix="http://www.xbrl.org/2013/inlineXBRL">'
    b"<body><div>STRATEGIC REPORT</div>"
    b"<p>Victrex plc consolidated revenue pension covenant going concern borrowings. "
    b"Segment information and related party transactions for the group. "
    b"Notes to the financial statements cover exceptional items and adjusting items. "
    b"Consolidated cash flow statement and consolidated balance sheet disclosures.</p>"
    b"</body></html>"
)


def test_extract_filing_document_text_parses_ch_zip_ixbrl_package():
    import io
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("reports/report.html", _VCT_IXBRL_FIXTURE_HTML)
    text = _extract_filing_document_text(buf.getvalue(), "application/zip")
    assert text is not None
    assert "STRATEGIC REPORT" in text
    assert "Victrex" in text


def test_refetch_companies_house_filing_bodies_vct_l_zip_ixbrl_gap(tmp_path, monkeypatch):
    """Regression: VCT.L FY2025 CH annual gap (ch_02793780_MzUwMzgzMTQyOWFkaXF6a2N4)."""
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    ch_url = (
        "https://document-api.company-information.service.gov.uk/document/"
        "7iLf3HQWfOUlSiKOvCISIf9zIePMlIhubeQAUqF0Ivg"
    )
    index = {
        "ticker": "VCT.L",
        "company_name": "Victrex plc",
        "filings": [
            {
                "id": "ch_02793780_MzUwMzgzMTQyOWFkaXF6a2N4",
                "source": "companies_house",
                "headline": "Companies House accounts — accounts-with-accounts-type-group",
                "published_at": "2026-02-09T00:00:00+00:00",
                "url": ch_url,
                "document_metadata_url": ch_url,
                "period": "annual",
                "has_body": False,
                "body_path": None,
                "priority": 100,
                "company_number": "02793780",
            }
        ],
        "summary": {"total": 1, "annual": 1, "with_body": 0},
    }
    (filings_dir / "filings_index.json").write_text(json.dumps(index), encoding="utf-8")
    body_text = (
        "A" * 220
        + " Victrex plc consolidated income statement pension covenant going concern borrowings"
    )
    monkeypatch.setenv("COMPANIES_HOUSE_API_KEY", "test-key")
    monkeypatch.setattr(
        "value_investor.research.filings._fetch_companies_house_body",
        lambda row: body_text if row.get("id") == "ch_02793780_MzUwMzgzMTQyOWFkaXF6a2N4" else None,
    )
    result = refetch_companies_house_filing_bodies(filings_dir, max_bodies=5)
    assert result["attempted"] == 1
    assert result["fetched"] == 1
    assert result["with_body_after"] == 1
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    assert saved["filings"][0]["has_body"] is True
    assert (filings_dir / "bodies" / "ch_02793780_MzUwMzgzMTQyOWFkaXF6a2N4.txt").exists()


def test_select_best_ch_body_text_prefers_ixbrl_over_shallow_pdf():
    from value_investor.research.filings import _select_best_ch_body_text

    shallow_pdf = "Strategic report and chairman's statement " + ("overview dividend revenue " * 80)
    ixbrl = "Defined benefit pension borrowings covenant going concern cash flow " + (
        "segment information " * 15
    )
    chosen = _select_best_ch_body_text(
        [
            (shallow_pdf, "application/pdf"),
            (ixbrl, "application/xhtml+xml"),
        ]
    )
    assert chosen is not None
    assert "borrowings" in chosen


def test_fetch_companies_house_body_vct_l_zip_ixbrl_end_to_end(monkeypatch):
    """End-to-end: zip-only CH metadata yields substantive Victrex accounts text."""
    import io
    import zipfile

    from value_investor.research.companies_house import MIME_ZIP, iter_ch_document_downloads
    from value_investor.research.filings import _fetch_companies_house_body

    ch_url = (
        "https://document-api.company-information.service.gov.uk/document/"
        "7iLf3HQWfOUlSiKOvCISIf9zIePMlIhubeQAUqF0Ivg"
    )
    html = _VCT_IXBRL_FIXTURE_HTML
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("reports/report.html", html)
    zip_payload = buf.getvalue()

    meta = {
        "links": {"document": "/document/vct/content"},
        "resources": {MIME_ZIP: {"content_length": len(zip_payload)}},
    }

    monkeypatch.setenv("COMPANIES_HOUSE_API_KEY", "test-key")
    monkeypatch.setattr(
        "value_investor.research.companies_house.fetch_document_metadata",
        lambda *args, **kwargs: meta,
    )
    monkeypatch.setattr(
        "value_investor.research.companies_house.fetch_document_bytes",
        lambda *args, **kwargs: (zip_payload, MIME_ZIP),
    )
    downloads = iter_ch_document_downloads(ch_url, api_key="test-key")
    assert len(downloads) == 1
    row = {
        "id": "ch_02793780_MzUwMzgzMTQyOWFkaXF6a2N4",
        "document_metadata_url": ch_url,
        "url": ch_url,
    }
    body = _fetch_companies_house_body(row)
    assert body is not None
    assert "Victrex" in body
    assert "STRATEGIC REPORT" in body


def test_refetch_missing_filing_bodies(tmp_path, monkeypatch):
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    index = {
        "filings": [
            {
                "id": "t1",
                "source": "ticker_rns_api",
                "headline": "Full Year Results",
                "published_at": "2026-07-01T07:00:00+00:00",
                "url": "https://www.investegate.co.uk/announcement/rns/example/fy/1",
                "period": "annual",
                "has_body": False,
                "body_path": None,
                "priority": 100,
            }
        ]
    }
    (filings_dir / "filings_index.json").write_text(json.dumps(index), encoding="utf-8")
    monkeypatch.setattr(
        "value_investor.research.filings.refetch_companies_house_filing_bodies",
        lambda *args, **kwargs: {
            "attempted": 0,
            "fetched": 0,
            "with_body_before": 0,
            "with_body_after": 0,
        },
    )
    monkeypatch.setattr(
        "value_investor.research.filings.fetch_filing_body",
        lambda url: "Body text " + ("x" * 220),
    )
    result = refetch_missing_filing_bodies(filings_dir, max_bodies=4)
    assert result["fetched"] == 1
    assert result["with_body_after"] == 1
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    assert saved["filings"][0]["has_body"] is True


def test_refetch_missing_filing_bodies_delegates_ch_rows(tmp_path, monkeypatch):
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    ch_url = "https://document-api.company-information.service.gov.uk/document/ch1"
    index = {
        "filings": [
            {
                "id": "ch_row",
                "source": "companies_house",
                "headline": "Companies House accounts",
                "url": ch_url,
                "document_metadata_url": ch_url,
                "period": "annual",
                "has_body": False,
                "body_path": None,
                "priority": 140,
            }
        ]
    }
    (filings_dir / "filings_index.json").write_text(json.dumps(index), encoding="utf-8")
    body_text = "A" * 220 + " statutory accounts pension going concern"
    monkeypatch.setattr(
        "value_investor.research.filings._fetch_companies_house_body",
        lambda row: body_text,
    )
    result = refetch_missing_filing_bodies(filings_dir, max_bodies=4)
    assert result["fetched"] == 1
    assert result["with_body_after"] == 1
    assert (filings_dir / "bodies" / "ch_row.txt").exists()


def test_eng_20261222_01_buy_tier_iwb_pipeline_eligible_aep_pattern(tmp_path: Path):
    """eng-20261222-01: buy-tier UK name with indexed-without-body gaps queues CH + Investegate."""
    from value_investor.research.filings import (
        buy_tier_indexed_without_body_ch_investegate_pipeline_eligible,
    )
    from value_investor.storage import write_json

    sources = tmp_path / "sources"
    filings_dir = sources / "filings"
    filings_dir.mkdir(parents=True)
    write_json(
        sources / "screening_snapshot.json",
        {"ticker": "AEP.L", "name": "AEP Plantations Plc", "signal": "strong_buy"},
        compact=True,
    )
    write_json(
        filings_dir / "filings_index.json",
        {
            "ticker": "AEP.L",
            "company_name": "AEP Plantations Plc",
            "regime": "uk_rns",
            "filings": [
                {
                    "id": "ch1",
                    "source": "companies_house",
                    "has_body": True,
                    "url": "https://document-api.company-information.service.gov.uk/document/a",
                },
                {
                    "id": "gn1",
                    "source": "google_news_investegate",
                    "has_body": False,
                    "url": "https://news.google.com/rss/articles/CBMiabc",
                    "headline": "Full Year Results",
                },
            ],
            "summary": {"total": 2, "with_body": 1},
        },
        compact=True,
    )
    assert buy_tier_indexed_without_body_ch_investegate_pipeline_eligible(
        sources_dir=sources,
        filings_dir=filings_dir,
        ticker="AEP.L",
        regime="uk_rns",
        company_name="AEP Plantations Plc",
    )


def test_eng_20261222_01_refetch_missing_delegates_buy_tier_to_uk_primary(
    tmp_path: Path, monkeypatch
):
    """eng-20261222-01: gap-fill prep routes buy-tier IWB through CH + Investegate primary pipeline."""
    sources = tmp_path / "sources"
    filings_dir = sources / "filings"
    filings_dir.mkdir(parents=True)
    from value_investor.storage import write_json

    write_json(
        sources / "screening_snapshot.json",
        {"ticker": "ITV.L", "name": "ITV plc", "signal": "buy"},
        compact=True,
    )
    write_json(
        filings_dir / "filings_index.json",
        {
            "ticker": "ITV.L",
            "company_name": "ITV plc",
            "regime": "uk_rns",
            "filings": [{"id": "r1", "has_body": False, "url": "https://example.com/rns"}],
            "summary": {"total": 1, "with_body": 0},
        },
        compact=True,
    )
    calls: list[str] = []

    def _uk_primary(*_args, **_kwargs):
        calls.append("uk_primary")
        return {
            "fetched": 1,
            "with_body_before": 0,
            "with_body_after": 1,
            "companies_house": {"fetched": 0},
            "rns": {"investegate": {"fetched": 1}},
            "note": "refetch_uk_primary_filing_bodies",
        }

    monkeypatch.setattr(
        "value_investor.research.filings.refetch_uk_primary_filing_bodies",
        _uk_primary,
    )
    monkeypatch.setattr(
        "value_investor.research.filings.refetch_companies_house_filing_bodies",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("CH-only path must not run")),
    )
    result = refetch_missing_filing_bodies(filings_dir, max_bodies=12)
    assert calls == ["uk_primary"]
    assert result["note"] == "refetch_missing_filing_bodies_buy_tier_ch_investegate_pipeline"
    assert result["fetched"] == 1


def test_eng_20261222_01_queue_buy_tier_refetch_invokes_ch_pipeline(tmp_path: Path, monkeypatch):
    """eng-20261222-01: queued refetch runs Companies House leg of UK primary pipeline."""
    from value_investor.research.filings import queue_buy_tier_ch_investegate_body_refetch
    from value_investor.storage import write_json

    sources = tmp_path / "sources"
    filings_dir = sources / "filings"
    filings_dir.mkdir(parents=True)
    write_json(
        sources / "screening_snapshot.json",
        {"ticker": "AEP.L", "signal": "strong_buy"},
        compact=True,
    )
    write_json(
        filings_dir / "filings_index.json",
        {
            "filings": [
                {"id": "gap", "source": "companies_house", "has_body": False, "url": "https://ch/x"}
            ],
            "summary": {"total": 1, "with_body": 0},
        },
        compact=True,
    )
    ch_ran = {"value": False}

    def _uk_primary(filings_dir, *, ticker, company_name, max_bodies):
        ch_ran["value"] = True
        return {
            "companies_house": {"attempted": 1, "fetched": 1},
            "rns": {"investegate": {"attempted": 1, "fetched": 0}},
            "fetched": 1,
            "with_body_before": 0,
            "with_body_after": 1,
        }

    monkeypatch.setattr(
        "value_investor.research.filings.refetch_uk_primary_filing_bodies",
        _uk_primary,
    )
    result = queue_buy_tier_ch_investegate_body_refetch(
        sources_dir=sources,
        filings_dir=filings_dir,
        ticker="AEP.L",
        company_name="AEP Plantations Plc",
        regime="uk_rns",
    )
    assert ch_ran["value"] is True
    assert result["queued"] is True
    assert result["note"] == "buy_tier_indexed_without_body_ch_investegate_pipeline"


def test_refetch_ticker_rns_api_filing_bodies_megp_prunes_and_downloads(tmp_path, monkeypatch):
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    pdf_url = "https://newswire.tickerapp.net/rns/2026-03-05/1234M/example.content.pdf"
    index = {
        "ticker": "MEGP.L",
        "company_name": "ME Group International plc",
        "filings": [
            {
                "id": "noise1",
                "source": "google_news_investegate",
                "headline": "Form 8.3 - Rotork plc - Investegate",
                "url": "https://news.google.com/rss/articles/noise",
                "period": "other",
                "has_body": False,
                "body_path": None,
                "priority": 0,
            },
            {
                "id": "megp1",
                "source": "ticker_rns_api",
                "headline": "ME Group Full Year Results",
                "published_at": "2026-03-05T00:00:00+00:00",
                "url": pdf_url,
                "period": "annual",
                "has_body": False,
                "body_path": None,
                "priority": 120,
            },
        ],
        "summary": {"total": 2, "with_body": 0},
    }
    (filings_dir / "filings_index.json").write_text(json.dumps(index), encoding="utf-8")
    megp_body = "ME Group International plc full year results " + ("revenue increased " * 30)
    monkeypatch.setattr(
        "value_investor.research.filings.fetch_rns_filing_body",
        lambda url: (megp_body, None) if url == pdf_url else (None, None),
    )
    result = refetch_ticker_rns_api_filing_bodies(
        filings_dir,
        ticker="MEGP.L",
        company_name="ME Group International plc",
        max_bodies=5,
    )
    assert result["pruned"] == 1
    assert result["attempted"] == 1
    assert result["fetched"] == 1
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    assert len(saved["filings"]) == 1
    assert saved["filings"][0]["id"] == "megp1"
    assert saved["filings"][0]["has_body"] is True
    assert (filings_dir / "bodies" / "megp1.txt").exists()


def test_fetch_filings_ticker_api_classifies_trading_update(monkeypatch):
    payload = {
        "data": [
            {
                "headline": "ME Group Q1 Trading Update",
                "symbol": "MEGP",
                "timestamp": "2026-05-14T07:00:00Z",
                "url": "https://newswire.tickerapp.net/rns/2026-05-14/1M/trading.pdf",
            },
        ],
    }
    monkeypatch.setattr(
        "value_investor.research.filings._http_get",
        lambda url, headers=None, timeout=60: json.dumps(payload).encode("utf-8"),
    )
    monkeypatch.setenv("TICKER_API_KEY", "test-key")
    from value_investor.research.filings import fetch_filings_ticker_api

    rows = fetch_filings_ticker_api(
        ticker="MEGP.L",
        company_name="ME Group International plc",
    )
    assert len(rows) == 1
    assert rows[0]["period"] == "trading_update"
    assert rows[0]["priority"] >= 60


def test_fetch_filings_ticker_api_prefers_pdf_publication(monkeypatch):
    payload = {
        "data": [
            {
                "headline": "ME Group Full Year Results",
                "symbol": "MEGP",
                "timestamp": "2026-03-01T07:00:00Z",
                "publications": [
                    {
                        "type": "html",
                        "url": "https://example.com/rns/html",
                    },
                    {
                        "type": "pdf",
                        "url": "https://newswire.tickerapp.net/rns/2026-03-01/1M/a.content.pdf",
                    },
                ],
            },
            {
                "headline": "Form 8.3 - Rotork plc",
                "symbol": "ROR",
                "timestamp": "2026-07-22T10:00:00Z",
                "url": "https://newswire.tickerapp.net/rns/2026-07-22/2M/b.content.pdf",
            },
        ],
    }
    monkeypatch.setattr(
        "value_investor.research.filings._http_get",
        lambda url, headers=None, timeout=60: json.dumps(payload).encode("utf-8"),
    )
    monkeypatch.setenv("TICKER_API_KEY", "test-key")
    from value_investor.research.filings import fetch_filings_ticker_api

    rows = fetch_filings_ticker_api(
        ticker="MEGP.L",
        company_name="ME Group International plc",
    )
    assert len(rows) == 1
    assert rows[0]["url"].endswith(".content.pdf")
    assert "ME Group" in rows[0]["headline"]


def test_classify_companies_house_period_group_and_interim():
    assert classify_companies_house_period("accounts-with-accounts-type-group") == "annual"
    assert classify_companies_house_period("accounts-with-accounts-type-interim") == "interim"
    assert classify_companies_house_period("accounts-with-accounts-type-full") == "annual"
    assert classify_companies_house_period("full", category="accounts") == "annual"


def test_classify_filing_entity_type_s838_from_body():
    row = {
        "source": "companies_house",
        "headline": "Companies House accounts — accounts-with-accounts-type-interim",
        "summary": "accounts-with-accounts-type-interim",
        "category": "accounts",
    }
    s838_body = (
        "Interim parent company financial statements for the 6-month period ended 30 June 2024. "
        "These interim accounts have been prepared, under sections 836 and 838 of the Companies Act 2006, "
        "for the purposes of confirming that the Company now has sufficient distributable reserves."
    )
    assert classify_filing_entity_type(row, body_snippet=s838_body) == "s838_holding"
    assert (
        classify_filing_entity_type(
            {
                "source": "companies_house",
                "headline": "Companies House accounts — accounts-with-accounts-type-group",
                "summary": "accounts-with-accounts-type-group",
            },
            body_snippet="Vistry Group PLC Annual Report 2022 Strategic report",
        )
        == "consolidated"
    )
    assert (
        classify_filing_entity_type(
            {"headline": "Form 8.3 - Rotork plc"},
        )
        == "holding_disclosure"
    )


def test_sanitize_filings_index_reclassifies_ch_period_and_entity_type(tmp_path: Path):
    filings_dir = tmp_path / "filings"
    bodies_dir = filings_dir / "bodies"
    bodies_dir.mkdir(parents=True)
    body_path = bodies_dir / "ch_interim.txt"
    body_path.write_text(
        "Interim parent company financial statements prepared under s838 of the Act "
        "for confirming distributable reserves. Information about Vistry Group PLC solely "
        "as an individual company.",
        encoding="utf-8",
    )
    (filings_dir / "filings_index.json").write_text(
        json.dumps(
            {
                "filings": [
                    {
                        "id": "ch_interim",
                        "source": "companies_house",
                        "headline": "Companies House accounts — accounts-with-accounts-type-interim",
                        "summary": "accounts-with-accounts-type-interim",
                        "period": "other",
                        "has_body": True,
                        "body_path": str(body_path),
                    },
                    {
                        "id": "ch_group",
                        "source": "companies_house",
                        "headline": "Companies House accounts — accounts-with-accounts-type-group",
                        "summary": "accounts-with-accounts-type-group",
                        "period": "other",
                        "has_body": False,
                    },
                ],
                "summary": {"total": 2, "with_body": 1, "annual": 0, "interim": 0, "other": 2},
            }
        ),
        encoding="utf-8",
    )
    from value_investor.research.filings import sanitize_filings_index

    result = sanitize_filings_index(
        filings_dir,
        company_name="Vistry Group PLC",
        ticker="VTY.L",
    )
    assert result["reclassified"] == 2
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    interim = next(row for row in saved["filings"] if row["id"] == "ch_interim")
    group = next(row for row in saved["filings"] if row["id"] == "ch_group")
    assert interim["period"] == "interim"
    assert interim["entity_type"] == "s838_holding"
    assert group["period"] == "annual"
    assert group["entity_type"] == "consolidated"
    assert saved["summary"]["annual"] == 1
    assert saved["summary"]["interim"] == 1


def test_classify_rns_headline_vty_annual_report_and_accounts_with_agm_notice():
    """eng-20260922-02: AR&A + AGM notice RNS is annual, not routine AGM trivia."""
    headline = "Annual Report and Accounts 2025 and Notice of AGM"
    assert classify_rns_headline(headline) == "annual"
    assert classify_filing_period(headline) == "annual"


def test_fetch_filings_investegate_company_vty_l_results_rns_periods(monkeypatch):
    """eng-20260922-02: Investegate issuer page tags Vistry statutory results headlines."""
    html = """
    <table>
      <tr>
        <td>27 Mar 2026</td><td>07:00 AM</td>
        <td><a href="https://www.investegate.co.uk/announcement/rns/vistry-group--vty/annual-report-and-accounts-2025-and-notice-of-agm/9496585">Annual Report and Accounts 2025 and Notice of AGM</a></td>
      </tr>
      <tr>
        <td>12 Sep 2024</td><td>07:00 AM</td>
        <td><a href="https://www.investegate.co.uk/announcement/rns/vistry-group--vty/half-year-results/1">Half Year Results</a></td>
      </tr>
    </table>
    """
    monkeypatch.setattr(
        "value_investor.research.filings._http_get",
        lambda url, headers=None, timeout=60: html.encode("utf-8"),
    )
    rows = fetch_filings_investegate_company(
        ticker="VTY.L",
        company_name="Vistry Group PLC",
    )
    by_headline = {row["headline"]: row["period"] for row in rows}
    assert by_headline["Annual Report and Accounts 2025 and Notice of AGM"] == "annual"
    assert by_headline["Half Year Results"] == "interim"


def test_filter_misattributed_filings_drops_vty_investegate_aggregator_pages():
    """eng-20260922-02: quarantine Short Positions and Across The Markets hub rows."""
    rows = [
        {
            "id": "short_pos",
            "source": "investegate_resolved",
            "headline": "Vistry Group (VTY) Short Positions - Investegate",
            "url": "https://www.investegate.co.uk/company/VTY/short-positions",
        },
        {
            "id": "digest",
            "source": "investegate_resolved",
            "headline": "Across The Markets: Vistry Group, Evoke, Babcock International - Investegate",
            "url": "https://www.investegate.co.uk/across-the-markets/across-the-markets-vistry-group-evoke-babcock-international",
        },
        {
            "id": "trading",
            "source": "investegate_direct",
            "headline": "Trading Update",
            "url": "https://www.investegate.co.uk/announcement/rns/vistry-group--vty/trading-update/9657171",
        },
    ]
    kept = filter_misattributed_filings(
        rows,
        company_name="Vistry Group PLC",
        ticker="VTY.L",
        regime="uk_rns",
    )
    assert [row["id"] for row in kept] == ["trading"]


def test_refresh_uk_filing_listings_merges_kgf_half_year_and_reconciles_orphan_body(
    tmp_path: Path, monkeypatch
):
    """eng-20260922-03: merge fresh Investegate H1 row and link pre-fetched orphan body."""
    filings_dir = tmp_path / "filings"
    bodies_dir = filings_dir / "bodies"
    bodies_dir.mkdir(parents=True)
    orphan_id = "0041639123b0a2b0"
    (bodies_dir / f"{orphan_id}.txt").write_text(
        "Kingfisher PLC Half year results for the six months ended 31 July 2026. "
        "Adjusted profit before tax £404m with revenue and cash flow commentary. "
        + ("Segment performance and dividend policy details. " * 30),
        encoding="utf-8",
    )
    annual_id = "9ad87b6b08ec41b6"
    (filings_dir / "filings_index.json").write_text(
        json.dumps(
            {
                "ticker": "KGF.L",
                "company_name": "Kingfisher plc",
                "filings": [
                    {
                        "id": annual_id,
                        "source": "investegate_direct",
                        "headline": "Final Results",
                        "published_at": "2026-03-24T00:00:00+00:00",
                        "url": "https://www.investegate.co.uk/announcement/rns/kingfisher--kgf/final-results/9487865",
                        "period": "annual",
                        "has_body": True,
                        "body_path": str(bodies_dir / f"{annual_id}.txt"),
                        "priority": 120,
                    },
                ],
                "summary": {"total": 1, "annual": 1, "interim": 0, "with_body": 1},
            }
        ),
        encoding="utf-8",
    )
    half_row = {
        "id": orphan_id,
        "source": "investegate_direct",
        "headline": "Half Year Results",
        "published_at": "2026-09-22T00:00:00+00:00",
        "url": "https://www.investegate.co.uk/announcement/rns/kingfisher--kgf/half-year-results/9783183",
        "period": "interim",
        "has_body": False,
        "body_path": None,
        "priority": 125,
    }
    monkeypatch.setattr(
        "value_investor.research.filings.fetch_filings_ticker_api",
        lambda **kwargs: [],
    )
    monkeypatch.setattr(
        "value_investor.research.filings.fetch_filings_investegate_company",
        lambda **kwargs: [half_row],
    )
    monkeypatch.setattr(
        "value_investor.research.companies_house.fetch_filings_companies_house",
        lambda **kwargs: [],
    )
    monkeypatch.setattr(
        "value_investor.research.filings.fetch_filings_ir_allowlist",
        lambda ticker, path=None: [],
    )
    meta = refresh_uk_filing_listings_into_index(
        filings_dir,
        ticker="KGF.L",
        company_name="Kingfisher plc",
    )
    assert meta["added"] == 1
    assert meta["added_interim"] == 1
    reconcile = reconcile_filings_index_body_flags(
        filings_dir,
        company_name="Kingfisher plc",
        ticker="KGF.L",
    )
    assert reconcile["restored"] == 1
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    interim_rows = [row for row in saved["filings"] if row.get("period") == "interim"]
    assert len(interim_rows) == 1
    assert interim_rows[0]["id"] == orphan_id
    assert interim_rows[0]["has_body"] is True


def test_classify_rns_headline_annual_interim_and_trading_update():
    assert classify_rns_headline("ME Group Full Year Results") == "annual"
    assert classify_rns_headline("Annual Financial Report") == "annual"
    assert classify_rns_headline("Half-year Financial Report") == "interim"
    assert classify_rns_headline("H1 FY27 Results") == "interim"
    assert classify_rns_headline("Half-year Results for the six months ended 30 June") == "interim"
    assert classify_rns_headline("ITV plc Q1 Trading Update") == "trading_update"
    assert (
        classify_rns_headline("Trading Statement for the 17 weeks ended 3 May") == "trading_update"
    )
    assert classify_rns_headline("Transaction in Own Shares") == "other"
    assert classify_rns_headline("Shell plc First Quarter 2026 Interim Dividend") == "other"


def test_eng_20261129_06_apply_headline_period_docs_h1_fy27_interim():
    """DOCS.L H1 FY27 Results must reclassify from mis-tagged annual to interim on sanitize."""
    from value_investor.research.filings import _apply_headline_period

    row = _apply_headline_period(
        {
            "headline": "H1 FY27 Results",
            "period": "annual",
            "source": "investegate_direct",
        }
    )
    assert row["period"] == "interim"


def test_classify_rns_headline_rio_l_routine_and_operating_rns():
    """eng-20260918-17: RIO.L AGM, ESG, smelter and production RNS period tags."""
    assert classify_rns_headline("2026 Annual General Meeting dates") == "other"
    assert classify_rns_headline("Notices of 2026 annual general meetings") == "other"
    assert classify_rns_headline("Report on Payments to Governments") == "other"
    assert classify_rns_headline("Publication of Supplementary Prospectus") == "other"
    assert classify_rns_headline("Mineral Resources and Ore Reserves updates") == "other"
    assert classify_rns_headline("Agreement to secure long-term future of Tomago") == "other"
    assert classify_rns_headline("Second quarter production results") == "trading_update"
    assert classify_rns_headline("Drilling/Production Report") == "trading_update"
    assert classify_rns_headline("2025 Annual Report") == "annual"
    assert classify_rns_headline("Rio Tinto Half Year Results") == "interim"


def test_apply_headline_period_rio_l_blocks_body_upgrade_for_svm_collab():
    """eng-20260918-17: third-party SVM collab body must not become period=annual."""
    body = "Annual report and consolidated income statement " + ("x" * 400)
    row = {
        "headline": "SVM Advances U.S. Strategy as Rio Collab Concludes - Investegate",
        "source": "investegate_resolved",
        "period": "other",
    }
    updated = _apply_headline_period(dict(row), body_snippet=body)
    assert updated["period"] == "other"


def test_fetch_filings_investegate_company_rio_l_operating_rns_periods(monkeypatch):
    """eng-20260918-17: Investegate fetch tags RIO operating RNS without annual inflation."""
    html = """
    <table>
      <tr>
        <td>15 Jul 2026</td><td>07:00 AM</td>
        <td><a href="https://www.investegate.co.uk/announcement/rns/rio-tinto--rio/q2-prod/1">Second quarter production results</a></td>
      </tr>
      <tr>
        <td>19 Feb 2026</td><td>07:00 AM</td>
        <td><a href="https://www.investegate.co.uk/announcement/rns/rio-tinto--rio/annual-report/2">2025 Annual Report</a></td>
      </tr>
      <tr>
        <td>10 Apr 2026</td><td>07:00 AM</td>
        <td><a href="https://www.investegate.co.uk/announcement/rns/rio-tinto--rio/agm/3">2026 Annual General Meeting dates</a></td>
      </tr>
    </table>
    """
    monkeypatch.setattr(
        "value_investor.research.filings._http_get",
        lambda url, headers=None, timeout=60: html.encode("utf-8"),
    )
    rows = fetch_filings_investegate_company(
        ticker="RIO.L",
        company_name="Rio Tinto Group",
    )
    by_headline = {row["headline"]: row["period"] for row in rows}
    assert by_headline["Second quarter production results"] == "trading_update"
    assert by_headline["2025 Annual Report"] == "annual"
    assert by_headline["2026 Annual General Meeting dates"] == "other"


def test_filter_misattributed_filings_drops_rio_l_svm_collateral_rns():
    rows = [
        {
            "id": "svm_noise",
            "source": "investegate_resolved",
            "headline": "SVM Advances U.S. Strategy as Rio Collab Concludes - Investegate",
        },
        {
            "id": "rio_results",
            "source": "investegate_direct",
            "headline": "2025 Annual Report",
        },
    ]
    filtered = filter_misattributed_filings(
        rows,
        company_name="Rio Tinto Group",
        ticker="RIO.L",
        regime="uk_rns",
    )
    assert [row["id"] for row in filtered] == ["rio_results"]


def test_classify_filing_period_annual_and_interim():
    assert (
        classify_filing_period("Shell Plc 4th Quarter 2025 and Full Year Unaudited Results")
        == "annual"
    )
    assert classify_filing_period("Shell Publishes Annual Report and Accounts") == "annual"
    assert classify_filing_period("CNQ 2025 Annual Information Form") == "annual"
    assert (
        classify_filing_period("IR allowlist document — CNQ_2025-AIF-March-25-2026.pdf") == "annual"
    )
    assert classify_filing_period("Half-year Results") == "interim"
    assert classify_filing_period("Q1 Trading Update") == "trading_update"
    assert classify_filing_period("Interim Results for the six months ended 30 June") == "interim"
    assert classify_filing_period("Transaction in Own Shares") == "other"
    assert classify_filing_period("Shell plc First Quarter 2026 Interim Dividend") == "other"
    assert classify_filing_period("Shell plc Announces Final Results of Exchange Offers") == "other"
    assert classify_filing_period("10-K", form="10-K") == "annual"
    assert classify_filing_period("10-Q", form="10-Q") == "interim"
    assert classify_filing_period("8-K", form="8-K") == "other"


def test_resolve_filings_regime_by_market_and_ticker():
    assert resolve_filings_regime("sp500", "ACN") == "sec_edgar"
    assert resolve_filings_regime("ftse350", "SHEL.L") == "uk_rns"
    assert resolve_filings_regime(None, "SHEL.L") == "uk_rns"
    assert resolve_filings_regime(None, "ACN") == "sec_edgar"
    assert resolve_filings_regime("asx200", "BHP.AX") == "asx_announcements"
    assert resolve_filings_regime(None, "BHP.AX") == "asx_announcements"
    assert resolve_filings_regime("euro_stoxx50", "SAP.DE") == "euro_filings"
    assert resolve_filings_regime("dax", "ADS.DE") == "euro_filings"
    assert resolve_filings_regime("cac40", "AIR.PA") == "euro_filings"
    assert resolve_filings_regime(None, "SAP.DE") == "euro_filings"
    assert resolve_filings_regime("nasdaq100", "AAPL") == "sec_edgar"
    assert resolve_filings_regime("ftse_smallcap", "ASIT.L") == "uk_rns"
    assert resolve_filings_regime("tsx60", "AEM.TO") == "tsx_announcements"
    assert resolve_filings_regime("aim", "ABDP.L") == "uk_rns"
    assert resolve_filings_regime("ibex35", "ACS.MC") == "euro_filings"
    assert resolve_filings_regime("hang_seng", "0005.HK") == "asia_filings"
    assert resolve_filings_regime("sti", "D05.SI") == "asia_filings"
    assert resolve_filings_regime("us_adr_asia", "BABA") == "sec_edgar"
    assert resolve_filings_regime(None, "AEM.TO") == "tsx_announcements"


def test_resolve_google_news_publisher_url_passthrough():
    assert resolve_google_news_publisher_url("https://sec.gov/foo") == "https://sec.gov/foo"
    assert resolve_google_news_publisher_url(None) is None


@patch("value_investor.research.filings.fetch_filings_google_news")
def test_fetch_filings_euro_news_uses_market_locale(mock_fetch):
    mock_fetch.return_value = []
    fetch_filings_euro_news(company_name="SAP SE", ticker="SAP.DE", market="dax")
    kwargs = mock_fetch.call_args.kwargs
    assert kwargs["hl"] == "de"
    assert kwargs["gl"] == "DE"
    assert "dgap.de" in kwargs["query"] or "eqs.com" in kwargs["query"]


def test_merge_filings_prefers_body_and_ticker_source():
    google = [
        {
            "id": "g1",
            "source": "google_news_investegate",
            "headline": "Example Half-year Results",
            "published_at": "2026-07-01T07:00:00+00:00",
            "url": "https://news.google.com/rss/articles/abc",
            "period": "interim",
            "has_body": False,
            "priority": 100,
        }
    ]
    ticker = [
        {
            "id": "t1",
            "source": "ticker_rns_api",
            "headline": "Example Half-year Results",
            "published_at": "2026-07-01T07:00:00+00:00",
            "url": "https://www.investegate.co.uk/announcement/rns/example/half-year/1",
            "period": "interim",
            "has_body": False,
            "priority": 100,
        }
    ]
    merged = merge_filings(google, ticker)
    assert len(merged) == 1
    assert merged[0]["source"] == "ticker_rns_api"


def test_reconcile_filing_body_flags_restores_disk_bodies(tmp_path: Path):
    bodies_dir = tmp_path / "bodies"
    bodies_dir.mkdir()
    row_id = "abcd1234abcd1234"
    body_path = bodies_dir / f"{row_id}.txt"
    body_path.write_text(
        "Annual results for Example PLC with revenue and profit and dividend commentary. "
        "The group reported strong revenue growth and operating profit improvement "
        "with net debt reduction and cash flow from operations remaining robust.",
        encoding="utf-8",
    )
    filings = [
        {
            "id": row_id,
            "headline": "Full Year Results",
            "published_at": "2026-01-01",
            "has_body": False,
            "body_path": None,
        }
    ]
    reconciled = reconcile_filing_body_flags(
        filings,
        bodies_dir,
        company_name="Example PLC",
        ticker="EXAM.L",
    )
    assert reconciled[0]["has_body"] is True
    assert reconciled[0]["body_path"] == str(body_path)


def test_reconcile_filings_index_body_flags_updates_summary(tmp_path: Path):
    filings_dir = tmp_path / "filings"
    bodies_dir = filings_dir / "bodies"
    bodies_dir.mkdir(parents=True)
    row_id = "abcd1234abcd1234"
    (bodies_dir / f"{row_id}.txt").write_text(
        "Interim results for Example PLC with revenue and operating profit growth. "
        "The group reported revenue and earnings improvement with dividend maintained "
        "and net debt reduced while cash flow from operations remained positive.",
        encoding="utf-8",
    )
    index = {
        "ticker": "EXAM.L",
        "filings": [
            {
                "id": row_id,
                "headline": "Half-year Results",
                "published_at": "2026-01-01",
                "has_body": False,
                "body_path": None,
            }
        ],
        "summary": {"with_body": 0, "annual": 0, "interim": 0, "other": 0},
    }
    (filings_dir / "filings_index.json").write_text(json.dumps(index), encoding="utf-8")
    result = reconcile_filings_index_body_flags(
        filings_dir,
        company_name="Example PLC",
        ticker="EXAM.L",
    )
    assert result["restored"] == 1
    data = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    assert data["summary"]["with_body"] == 1


def test_ingest_filings_preserves_prior_body_on_reingest(tmp_path: Path):
    filings_dir = tmp_path / "filings"
    bodies_dir = filings_dir / "bodies"
    bodies_dir.mkdir(parents=True)
    row_id = "abcd1234abcd1234"
    body_path = bodies_dir / f"{row_id}.txt"
    body_path.write_text(
        "Annual results for Example PLC with revenue and profit and dividend commentary. "
        "The group reported strong revenue growth and operating profit improvement "
        "with net debt reduction and cash flow from operations remaining robust.",
        encoding="utf-8",
    )
    prior = {
        "ticker": "EXAM.L",
        "company_name": "Example PLC",
        "filings": [
            {
                "id": row_id,
                "source": "investegate_rns_full",
                "headline": "Full Year Results",
                "published_at": "2026-02-05T07:00:00+00:00",
                "url": "https://www.investegate.co.uk/announcement/rns/example/full-year/1",
                "period": "annual",
                "has_body": True,
                "body_path": str(body_path),
                "priority": 120,
            }
        ],
        "summary": {"with_body": 1, "annual": 1, "interim": 0, "other": 0},
    }
    (filings_dir / "filings_index.json").write_text(json.dumps(prior), encoding="utf-8")

    fresh_rows = [
        {
            "id": row_id,
            "source": "google_news_investegate",
            "headline": "Full Year Results",
            "published_at": "2026-02-05T07:00:00+00:00",
            "url": "https://news.google.com/rss/articles/x",
            "period": "annual",
            "has_body": False,
            "body_path": None,
            "priority": 120,
        }
    ]
    with (
        patch("value_investor.research.filings.fetch_filings_ticker_api", return_value=[]),
        patch("value_investor.research.filings.fetch_filings_google_news", return_value=fresh_rows),
        patch("value_investor.research.filings.fetch_filing_body", return_value=None),
        patch(
            "value_investor.research.companies_house.fetch_filings_companies_house",
            return_value=[],
        ),
        patch("value_investor.research.filings.fetch_filings_ir_allowlist", return_value=[]),
        patch(
            "value_investor.research.filings.fetch_filings_investegate_company",
            return_value=[],
        ),
    ):
        meta = ingest_filings(
            ticker="EXAM.L",
            company_name="Example PLC",
            sources_dir=tmp_path,
        )

    assert meta["filings_summary"]["with_body"] >= 1
    data = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    assert any(row.get("has_body") for row in data["filings"])


def test_summarize_filings_counts_periods():
    filings = [
        {"period": "annual", "has_body": True},
        {"period": "interim", "has_body": False},
        {"period": "interim", "has_body": True},
        {"period": "trading_update", "has_body": True},
        {"period": "other", "has_body": False},
    ]
    summary = summarize_filings(filings)
    assert summary == {
        "total": 5,
        "annual": 1,
        "interim": 2,
        "trading_update": 1,
        "other": 1,
        "with_body": 3,
        "period_coverage": {
            "annual": {"total": 1, "with_body": 1},
            "interim": {"total": 2, "with_body": 1},
            "trading_update": {"total": 1, "with_body": 1},
            "other": {"total": 1, "with_body": 0},
        },
    }


def test_period_body_coverage_from_rns_index_rows():
    filings = [
        {
            "headline": "ME Group Full Year Results",
            "period": classify_rns_headline("ME Group Full Year Results"),
            "has_body": True,
        },
        {
            "headline": "ME Group Q1 Trading Update",
            "period": classify_rns_headline("ME Group Q1 Trading Update"),
            "has_body": False,
        },
    ]
    assert filings[0]["period"] == "annual"
    assert filings[1]["period"] == "trading_update"
    coverage = period_body_coverage(filings)
    assert coverage["annual"] == {"total": 1, "with_body": 1}
    assert coverage["trading_update"] == {"total": 1, "with_body": 0}


def test_ingest_filings_writes_index(tmp_path: Path):
    fake_rows = [
        {
            "id": "abcd1234abcd1234",
            "source": "google_news_investegate",
            "headline": "Example Full Year Results",
            "published_at": "2026-02-05T07:00:00+00:00",
            "url": "https://news.google.com/rss/articles/x",
            "period": "annual",
            "category": None,
            "summary": "",
            "has_body": False,
            "body_path": None,
            "priority": 120,
        },
        {
            "id": "efefefefefefefef",
            "source": "google_news_investegate",
            "headline": "Example Half-year Results",
            "published_at": "2025-08-01T07:00:00+00:00",
            "url": "https://news.google.com/rss/articles/y",
            "period": "interim",
            "category": None,
            "summary": "",
            "has_body": False,
            "body_path": None,
            "priority": 100,
        },
    ]
    with (
        patch("value_investor.research.filings.fetch_filings_ticker_api", return_value=[]),
        patch("value_investor.research.filings.fetch_filings_google_news", return_value=fake_rows),
        patch("value_investor.research.filings.fetch_filing_body", return_value=None),
        patch(
            "value_investor.research.companies_house.fetch_filings_companies_house",
            return_value=[],
        ),
        patch("value_investor.research.filings.fetch_filings_ir_allowlist", return_value=[]),
    ):
        meta = ingest_filings(
            ticker="EXAM.L",
            company_name="Example PLC",
            sources_dir=tmp_path,
        )

    index_path = Path(meta["filings_index_path"])
    assert index_path.exists()
    data = json.loads(index_path.read_text(encoding="utf-8"))
    assert data["ticker"] == "EXAM.L"
    assert data["summary"]["annual"] == 1
    assert data["summary"]["interim"] == 1
    assert (tmp_path / "filings" / "filings_index.json").exists()


def test_ingest_research_sources_keeps_filings_separate_from_yahoo(tmp_path: Path):
    sources = tmp_path / "sources"
    with (
        patch(
            "value_investor.research.ingest.fetch_annual_financials",
            return_value={
                "ticker": "EXAM.L",
                "income_statement": {"2025": {"Total Revenue": 1.0}},
                "balance_sheet": {},
                "cash_flow": {},
                "quarterly_income": {
                    "2025-04-30": {"Diluted EPS": 0.0648, "Total Revenue": 315_400_000.0},
                },
                "quarterly_cashflow": {
                    "2025-04-30": {
                        "Operating Cash Flow": 25_200_000.0,
                        "Free Cash Flow": 20_000_000.0,
                    }
                },
                "cashflow_metrics": {
                    "free_cashflow_ttm": 15_600_000.0,
                },
            },
        ),
        patch("value_investor.research.ingest.fetch_yfinance_news", return_value=[]),
        patch("value_investor.research.ingest.fetch_google_news_rss", return_value=[]),
        patch(
            "value_investor.research.filings.fetch_filings_ticker_api",
            return_value=[],
        ),
        patch(
            "value_investor.research.filings.fetch_filings_google_news",
            return_value=[
                {
                    "id": "f1f1f1f1f1f1f1f1",
                    "source": "google_news_investegate",
                    "headline": "Example PLC Full Year Results",
                    "published_at": "2026-02-01T07:00:00+00:00",
                    "url": "https://news.google.com/rss/articles/z",
                    "period": "annual",
                    "category": None,
                    "summary": "",
                    "has_body": False,
                    "body_path": None,
                    "priority": 120,
                }
            ],
        ),
        patch("value_investor.research.filings.fetch_filing_body", return_value=None),
        patch(
            "value_investor.research.companies_house.fetch_filings_companies_house",
            return_value=[],
        ),
        patch("value_investor.research.filings.fetch_filings_ir_allowlist", return_value=[]),
        patch(
            "value_investor.research.filings.queue_buy_tier_ch_investegate_body_refetch",
            return_value={"skipped": True, "queued": False},
        ),
    ):
        meta = ingest_research_sources(
            ticker="EXAM.L",
            company_name="Example PLC",
            screening_snapshot={"ticker": "EXAM.L", "signal": "strong_buy"},
            sources_dir=sources,
        )

    assert (sources / "financials_annual.json").exists()
    assert (sources / "filings" / "filings_index.json").exists()
    assert meta["filings_summary"]["annual"] == 1
    # Yahoo and filings remain distinct files
    yahoo = json.loads((sources / "financials_annual.json").read_text(encoding="utf-8"))
    filings = json.loads((sources / "filings" / "filings_index.json").read_text(encoding="utf-8"))
    assert "income_statement" in yahoo
    assert "filings" in filings
    assert yahoo != filings
    snapshot = json.loads((sources / "screening_snapshot.json").read_text(encoding="utf-8"))
    assert snapshot["yahoo_quarterly"]["quarterly_income"][0]["period_label"] == "2025-04-30"
    assert snapshot["yahoo_quarterly"]["quarterly_cashflow"][0]["period_label"] == "2025-04-30"


def test_ingest_filings_saves_body_for_direct_url(tmp_path: Path):
    rows = [
        {
            "id": "bodybodybodybody",
            "source": "ticker_rns_api",
            "headline": "Example Half-year Results",
            "published_at": "2026-07-01T07:00:00+00:00",
            "url": "https://www.investegate.co.uk/announcement/rns/example--ex/half-year/1",
            "period": "interim",
            "category": "Half-year Report",
            "summary": "",
            "has_body": False,
            "body_path": None,
            "priority": 100,
        }
    ]
    body_text = "A" * 250 + " revenue increased and cash generation remained solid."
    with (
        patch("value_investor.research.filings.fetch_filings_ticker_api", return_value=rows),
        patch("value_investor.research.filings.fetch_filings_google_news", return_value=[]),
        patch(
            "value_investor.research.companies_house.fetch_filings_companies_house",
            return_value=[],
        ),
        patch("value_investor.research.filings.fetch_filings_ir_allowlist", return_value=[]),
        patch("value_investor.research.filings.fetch_filing_body", return_value=body_text),
        patch("value_investor.research.filings.resolve_sec_cik", return_value=None),
    ):
        meta = ingest_filings(
            ticker="EX.L",
            company_name="Example",
            sources_dir=tmp_path,
        )

    assert meta["filings_summary"]["with_body"] == 1
    bodies = list((tmp_path / "filings" / "bodies").glob("*.txt"))
    assert len(bodies) == 1
    assert "revenue increased" in bodies[0].read_text(encoding="utf-8")


def test_ingest_filings_sec_edgar_writes_annual_interim_bodies(tmp_path: Path):
    sec_rows = [
        {
            "id": "sec10k10k10k10k",
            "source": "sec_edgar",
            "headline": "10-K: Annual report",
            "published_at": "2026-02-10T00:00:00+00:00",
            "url": "https://www.sec.gov/Archives/edgar/data/91142/000009114226000008/aos-20251231.htm",
            "period": "annual",
            "category": "10-K",
            "form": "10-K",
            "summary": "",
            "has_body": False,
            "body_path": None,
            "priority": 130,
        },
        {
            "id": "sec10q10q10q10q",
            "source": "sec_edgar",
            "headline": "10-Q: Quarterly report",
            "published_at": "2026-04-30T00:00:00+00:00",
            "url": "https://www.sec.gov/Archives/edgar/data/91142/000009114226000084/aos-20260331.htm",
            "period": "interim",
            "category": "10-Q",
            "form": "10-Q",
            "summary": "",
            "has_body": False,
            "body_path": None,
            "priority": 100,
        },
    ]
    body_text = "A" * 250 + " Item 8 Financial Statements and Consolidated Balance Sheets."
    with (
        patch("value_investor.research.filings.fetch_filings_sec_edgar", return_value=sec_rows),
        patch("value_investor.research.filings.fetch_filing_body", return_value=body_text),
        patch("value_investor.research.filings.fetch_filings_ticker_api") as uk_api,
        patch("value_investor.research.filings.fetch_filings_google_news") as uk_news,
        patch(
            "value_investor.research.sec_companyfacts.refresh_sec_companyfacts_source",
            return_value={"written": True, "ticker": "AOS"},
        ) as companyfacts,
    ):
        meta = ingest_filings(
            ticker="AOS",
            company_name="A. O. Smith Corporation",
            sources_dir=tmp_path,
            market="sp500",
        )

    uk_api.assert_not_called()
    uk_news.assert_not_called()
    companyfacts.assert_called_once_with(ticker="AOS", sources_dir=tmp_path)
    assert meta["sec_companyfacts_refresh"] == {"written": True, "ticker": "AOS"}
    assert meta["filings_regime"] == "sec_edgar"
    assert meta["filings_summary"]["annual"] == 1
    assert meta["filings_summary"]["interim"] == 1
    assert meta["filings_summary"]["with_body"] == 2
    index = json.loads(Path(meta["filings_index_path"]).read_text(encoding="utf-8"))
    assert index["regime"] == "sec_edgar"
    assert index["sources_used"] == ["sec_edgar"]


def test_ingest_filings_asx_regime(tmp_path: Path):
    asx_rows = [
        {
            "id": "asxasxasxasxasxa",
            "source": "google_news_asx",
            # Must mention issuer — euro/asx google_news rows are filtered for relevance.
            "headline": "BHP Group Full Year Results",
            "published_at": "2026-02-05T07:00:00+00:00",
            "url": "https://news.google.com/rss/articles/asx1",
            "period": "annual",
            "category": None,
            "summary": "",
            "has_body": False,
            "body_path": None,
            "priority": 120,
        }
    ]
    with (
        patch("value_investor.research.filings.fetch_filings_asx_direct", return_value=[]),
        patch("value_investor.research.filings.fetch_filings_asx_news", return_value=asx_rows),
        patch("value_investor.research.filings.fetch_filing_body", return_value=None),
        patch("value_investor.research.filings.fetch_filings_sec_edgar") as sec,
        patch("value_investor.research.filings.fetch_filings_ticker_api") as uk_api,
    ):
        meta = ingest_filings(
            ticker="BHP.AX",
            company_name="BHP Group",
            sources_dir=tmp_path,
            market="asx200",
        )
    sec.assert_not_called()
    uk_api.assert_not_called()
    assert meta["filings_regime"] == "asx_announcements"
    assert meta["filings_summary"]["annual"] == 1
    index = json.loads(Path(meta["filings_index_path"]).read_text(encoding="utf-8"))
    assert index["regime"] == "asx_announcements"


def test_ingest_filings_euro_regime_includes_sec_dual_list(tmp_path: Path):
    euro_rows = [
        {
            "id": "euroeuroeuroeuro",
            "source": "google_news_euro",
            "headline": "SAP Full Year Results",
            "published_at": "2026-01-15T07:00:00+00:00",
            "url": "https://news.google.com/rss/articles/euro1",
            "period": "annual",
            "category": None,
            "summary": "",
            "has_body": False,
            "body_path": None,
            "priority": 120,
        }
    ]
    sec_rows = [
        {
            "id": "sec20f20f20f20f",
            "source": "sec_edgar",
            "headline": "20-F: SAP SE Annual report",
            "published_at": "2026-02-20T00:00:00+00:00",
            "url": "https://www.sec.gov/Archives/edgar/data/1/0001/sap-20f.htm",
            "period": "annual",
            "category": "20-F",
            "form": "20-F",
            "summary": "",
            "has_body": False,
            "body_path": None,
            "priority": 130,
        }
    ]
    with (
        patch("value_investor.research.filings.fetch_filings_euro_news", return_value=euro_rows),
        patch("value_investor.research.filings.fetch_filings_esef_direct", return_value=[]),
        patch("value_investor.research.filings.fetch_filings_belgium_official", return_value=[]),
        patch("value_investor.research.filings.fetch_filings_investegate_company", return_value=[]),
        patch("value_investor.research.filings.fetch_filings_ir_allowlist", return_value=[]),
        patch(
            "value_investor.research.filings._sec_edgar_supplement_allowed",
            return_value=True,
        ),
        patch(
            "value_investor.research.filings.fetch_filings_sec_edgar", return_value=sec_rows
        ) as sec,
        patch("value_investor.research.filings.fetch_filing_body", return_value=None),
        patch("value_investor.research.filings.fetch_filings_ticker_api") as uk_api,
    ):
        meta = ingest_filings(
            ticker="SAP.DE",
            company_name="SAP SE",
            sources_dir=tmp_path,
            market="euro_stoxx50",
        )
    uk_api.assert_not_called()
    sec.assert_called_once_with(ticker="SAP", include_current_reports=False)
    assert meta["filings_regime"] == "euro_filings"
    assert meta["filings_summary"]["annual"] >= 1
    index = json.loads(Path(meta["filings_index_path"]).read_text(encoding="utf-8"))
    assert index["regime"] == "euro_filings"
    assert "google_news_euro" in index["sources_used"]
    assert "sec_edgar" in index["sources_used"]


def test_ingest_filings_uk_rns_includes_sec_when_dual_listed(tmp_path: Path):
    uk_rows = [
        {
            "id": "ukukukukukukukuk",
            "source": "ticker_rns_api",
            "headline": "Rio Tinto Full Year Results",
            "published_at": "2026-02-20T07:00:00+00:00",
            "url": "https://www.investegate.co.uk/announcement/rns/rio/fy/1",
            "period": "annual",
            "category": None,
            "summary": "",
            "has_body": False,
            "body_path": None,
            "priority": 120,
        }
    ]
    sec_rows = [
        {
            "id": "sec20f20f20f20f",
            "source": "sec_edgar",
            "headline": "20-F: Annual report",
            "published_at": "2026-02-20T00:00:00+00:00",
            "url": "https://www.sec.gov/Archives/edgar/data/863064/0001/rio-20251231.htm",
            "period": "annual",
            "category": "20-F",
            "form": "20-F",
            "summary": "",
            "has_body": False,
            "body_path": None,
            "priority": 130,
        }
    ]
    with (
        patch("value_investor.research.filings.fetch_filings_ticker_api", return_value=uk_rows),
        patch("value_investor.research.filings.fetch_filings_google_news", return_value=[]),
        patch(
            "value_investor.research.companies_house.fetch_filings_companies_house",
            return_value=[],
        ),
        # ingest_filings gates SEC via _sec_edgar_supplement_allowed (networked CIK
        # lookup). Patch that — not only the thin _uk_ticker_sec_dual_listed wrapper —
        # so CI rate-limits on resolve_sec_cik cannot skip the SEC call.
        patch(
            "value_investor.research.filings._sec_edgar_supplement_allowed",
            return_value=True,
        ),
        patch("value_investor.research.filings._uk_ticker_sec_dual_listed", return_value=True),
        patch(
            "value_investor.research.filings.fetch_filings_sec_edgar",
            return_value=sec_rows,
        ) as sec,
        patch("value_investor.research.filings.fetch_filings_ir_allowlist", return_value=[]),
        patch("value_investor.research.filings.fetch_filing_body", return_value=None),
    ):
        meta = ingest_filings(
            ticker="RIO.L",
            company_name="Rio Tinto plc",
            sources_dir=tmp_path,
            market="ftse350",
        )

    sec.assert_called_once_with(ticker="RIO", include_current_reports=False)
    assert meta["filings_regime"] == "uk_rns"
    index = json.loads(Path(meta["filings_index_path"]).read_text(encoding="utf-8"))
    assert "sec_edgar" in index["sources_used"]
    assert "SEC 20-F when dual-listed" in index["note"]


def test_issuer_matches_sec_name_rejects_us_homonyms():
    from value_investor.research.filings import _issuer_matches_sec_name

    assert (
        _issuer_matches_sec_name(
            "Costain Group PLC",
            "COSTCO WHOLESALE CORP /NEW",
            "COST.L",
        )
        is False
    )
    assert (
        _issuer_matches_sec_name(
            "Shell plc",
            "Shell plc",
            "SHEL.L",
        )
        is True
    )
    assert (
        _issuer_matches_sec_name(
            "Rio Tinto Group",
            "RIO TINTO PLC",
            "RIO.L",
        )
        is True
    )


def test_uk_ticker_sec_dual_listed_rejects_costain_costco_collision(monkeypatch):
    monkeypatch.setattr(
        "value_investor.research.filings.resolve_sec_cik",
        lambda ticker: 909832 if ticker == "COST" else None,
    )
    monkeypatch.setattr(
        "value_investor.research.filings._sec_submissions_entity_name",
        lambda cik: "COSTCO WHOLESALE CORP /NEW",
    )
    assert _uk_ticker_sec_dual_listed("COST.L", "Costain Group PLC") is False


def test_sec_edgar_supplement_rejects_vinci_dg_collision(monkeypatch):
    monkeypatch.setattr(
        "value_investor.research.filings.resolve_sec_cik",
        lambda ticker: 29534 if ticker == "DG" else None,
    )
    monkeypatch.setattr(
        "value_investor.research.filings._sec_submissions_entity_name",
        lambda cik: "DOLLAR GENERAL CORP",
    )
    assert _sec_edgar_supplement_allowed("DG.PA", "Vinci SA") is False


def test_fetch_filings_sec_edgar_keeps_annual_amid_recent_6k_flood(monkeypatch):
    """Annual forms must not be dropped when interim 6-K rows fill the max_items window."""
    from value_investor.research.filings import fetch_filings_sec_edgar

    filing_day = datetime.now(UTC).strftime("%Y-%m-%d")
    recent_forms = ["6-K"] * 45 + ["20-F"]
    payload = {
        "filings": {
            "recent": {
                "form": recent_forms,
                "filingDate": [filing_day] * len(recent_forms),
                "accessionNumber": [f"0001193125-26-{i:06d}" for i in range(len(recent_forms))],
                "primaryDocument": ["d6k.htm"] * (len(recent_forms) - 1) + ["d20f.htm"],
                "primaryDocDescription": [""] * len(recent_forms),
            }
        }
    }

    monkeypatch.setattr(
        "value_investor.research.filings.resolve_sec_cik",
        lambda ticker: 12345,
    )

    def _fake_http_get(url, *, headers=None, timeout=None):
        return json.dumps(payload).encode("utf-8")

    monkeypatch.setattr("value_investor.research.filings._http_get", _fake_http_get)

    rows = fetch_filings_sec_edgar(ticker="ABEV", max_items=40)
    annual_20f = [
        row
        for row in rows
        if str(row.get("form") or "") == "20-F" and row.get("period") == "annual"
    ]
    assert len(annual_20f) == 1


def test_filter_misattributed_filings_drops_uk_rns_google_news_noise():
    rows = [
        {
            "id": "bad",
            "source": "google_news_investegate",
            "headline": "Development Partnership for 294-unit hotel - Investegate",
        },
        {
            "id": "good",
            "source": "ticker_rns_api",
            "headline": "ME Group Full Year Results",
        },
    ]
    filtered = filter_misattributed_filings(
        rows,
        company_name="ME Group International plc",
        ticker="MEGP.L",
        regime="uk_rns",
    )
    assert [row["id"] for row in filtered] == ["good"]


def test_headline_relevant_to_issuer_hm_b_rejects_prison_accepts_brand():
    """HM-B.ST must not treat HM Prison / (publ)→public noise as issuer hits."""
    company = "H & M Hennes & Mauritz AB (publ)"
    reject = [
        "Sentences of imprisonment for public protection: HM Prison and "
        "Probation Service annual report - House of Lords Library",
        "Royal Lodge lease arrangements: Public Accounts Committee to seek "
        "further information - UK Parliament",
    ]
    accept = [
        "H&M Group Year-End Report 2025",
        "H & M Hennes & Mauritz AB Full-year report 2025",
        "Hennes & Mauritz AB Nine-month report 2026",
    ]
    for headline in reject:
        assert headline_relevant_to_issuer(headline, company, "HM-B.ST") is False
    for headline in accept:
        assert headline_relevant_to_issuer(headline, company, "HM-B.ST") is True


def test_filter_misattributed_filings_drops_euro_hm_b_google_news_noise():
    rows = [
        {
            "id": "prison",
            "source": "google_news_euro",
            "headline": (
                "Sentences of imprisonment for public protection: HM Prison and "
                "Probation Service annual report - House of Lords Library"
            ),
        },
        {
            "id": "good",
            "source": "google_news_euro",
            "headline": "H&M Group Annual and sustainability report 2025",
        },
        {
            "id": "esef",
            "source": "esef_direct",
            "headline": "Something kept regardless of headline filter",
        },
    ]
    filtered = filter_misattributed_filings(
        rows,
        company_name="H & M Hennes & Mauritz AB (publ)",
        ticker="HM-B.ST",
        regime="euro_filings",
    )
    assert [row["id"] for row in filtered] == ["good", "esef"]


def test_google_news_symbol_clause_skips_two_letter_class_root():
    """HM from HM-B is too ambiguous for Google News (HM Prison collisions)."""
    clause = _google_news_symbol_clause("HM-B.ST")
    assert '"HM-B.ST"' in clause
    assert '"HM-B"' in clause
    assert " OR HM" not in clause
    assert not clause.endswith(" OR HM")
    # 3+ letter class roots (GIB from GIB-A) remain.
    gib = _google_news_symbol_clause("GIB-A.TO")
    assert "GIB" in gib


def test_builtin_ir_allowlist_includes_hm_b_st():
    from value_investor.research.filings import _BUILTIN_IR_URLS

    urls = _BUILTIN_IR_URLS.get("HM-B.ST") or []
    assert any("hmgroup.com" in url and "Annual" in url for url in urls)
    assert any("Full-year-report" in url for url in urls)


def test_builtin_ir_allowlist_includes_oiz_ir():
    """euro_depth unmeasured OIZ.IR needs Origin Enterprises IR seeds (empty discovery)."""
    from value_investor.research.filings import _BUILTIN_IR_URLS, fetch_filings_ir_allowlist

    urls = _BUILTIN_IR_URLS.get("OIZ.IR") or []
    assert any("Origin-Enterprises-Annual-Report-FY25" in url for url in urls)
    assert any("Preliminary-Results-FY26.pdf" in url for url in urls)
    rows = fetch_filings_ir_allowlist("OIZ.IR")
    assert len(rows) >= 4
    assert all(row.get("source") == "ir_allowlist" for row in rows)
    # Base symbol key also resolves (euro_filings sometimes strips suffix).
    assert len(fetch_filings_ir_allowlist("OIZ")) >= 4


def test_eng_20261202_04_oiz_ir_allowlist_periods():
    """eng-20261202-04: Origin Enterprises presentation + trading PDFs need explicit periods."""
    rows = fetch_filings_ir_allowlist("OIZ.IR")
    by_url = {row["url"]: row["period"] for row in rows}
    assert (
        by_url[
            "https://wp-origin-resources-2024.s3.eu-west-2.amazonaws.com/media/2026/03/Origin-Enterprises-plc-Interim-Results-FY26-Presentation.pdf"
        ]
        == "interim"
    )
    assert (
        by_url[
            "https://wp-origin-resources-2024.s3.eu-west-2.amazonaws.com/media/2026/06/Origin-Enterprises-plc-Q3-Trading-Update-11.06.26.pdf"
        ]
        == "trading_update"
    )
    assert (
        by_url[
            "https://wp-origin-resources-2024.s3.eu-west-2.amazonaws.com/media/2025/11/Q1-FY26-Trading-Update.pdf"
        ]
        == "trading_update"
    )


def test_eng_20261206_05_builtin_ir_allowlist_includes_hik_fy_presentation():
    """eng-20261206-05: HIK.L healthcare buy-tier needs FY results-presentation deck on allowlist."""
    from value_investor.research.filings import _BUILTIN_IR_URLS, fetch_filings_ir_allowlist

    fy_deck = (
        "https://www.hikma.com/media/d54itxkb/"
        "hikma-pharmaceuticals-plc-2025-fy-presentation-vfinal-260226.pdf"
    )
    assert fy_deck in (_BUILTIN_IR_URLS.get("HIK.L") or [])
    rows = fetch_filings_ir_allowlist("HIK.L")
    by_url = {row["url"]: row for row in rows}
    assert fy_deck in by_url
    assert by_url[fy_deck]["period"] == "annual"
    assert by_url[fy_deck]["source"] == "ir_allowlist"


def test_eng_20261206_05_ir_allowlist_results_presentation_periods_hik_megp_itv():
    """eng-20261206-05: healthcare/media/discretion presentation decks classify as annual/interim."""
    rows_by_ticker = {
        ticker: {row["url"]: row["period"] for row in fetch_filings_ir_allowlist(ticker)}
        for ticker in ("HIK.L", "MEGP.L", "ITV.L")
    }
    assert (
        rows_by_ticker["HIK.L"][
            "https://www.hikma.com/media/5nyls5gx/"
            "hikma-2025-interim-results-presentation-07-aug-2025.pdf"
        ]
        == "interim"
    )
    assert (
        rows_by_ticker["MEGP.L"][
            "https://me-group.com/wp-content/uploads/2026/03/"
            "ME-Group-2025-Annual-Results-Presentation.pdf"
        ]
        == "annual"
    )
    assert (
        rows_by_ticker["MEGP.L"][
            "https://me-group.com/wp-content/uploads/2026/07/"
            "260713-ME-Group-2026-Interim-Results-Presentation.pdf"
        ]
        == "interim"
    )
    assert (
        rows_by_ticker["ITV.L"][
            "https://www.itvplc.com/~/media/Files/I/ITV-PLC-V2/"
            "ITV%20Plc%202025%20FY%20Results%20Presentation.pdf"
        ]
        == "annual"
    )
    assert (
        rows_by_ticker["ITV.L"][
            "https://www.itvplc.com/~/media/Files/I/ITV-PLC-V2/2026-IR/"
            "2026-half-year-results-materials/ITV-plc-2026-half-year-results-presentation.pdf"
        ]
        == "interim"
    )


def test_eng_20261206_05_refetch_ir_presentation_sources_hik_fy_deck(tmp_path: Path, monkeypatch):
    """eng-20261206-05: HIK.L FY results-presentation refetch writes OCF bridge metrics."""
    fy_url = (
        "https://www.hikma.com/media/d54itxkb/"
        "hikma-pharmaceuticals-plc-2025-fy-presentation-vfinal-260226.pdf"
    )
    sample_body = (
        "Hikma Pharmaceuticals 2025 Full year results\n"
        "Three high quality businesses\n"
        "Injectables Branded Hikma Rx\n"
        "Cash flow, capex, and balance sheet\n"
        "Dec 2024 Dec 2025 Operating cash flow 564 436 Operating cash flow/revenue 18.0% 13.0%\n"
        + ("detail " * 400)
    )
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    sources_dir = tmp_path / "sources"
    sources_dir.mkdir()
    (filings_dir / "filings_index.json").write_text(
        json.dumps({"filings": [], "summary": {}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "value_investor.research.filings.load_ir_url_allowlist",
        lambda path=None: {"HIK.L": [fy_url]},
    )
    monkeypatch.setattr(
        "value_investor.research.filings.fetch_filing_body",
        lambda url: sample_body if url == fy_url else None,
    )
    result = refetch_ir_presentation_sources(
        filings_dir,
        ticker="HIK.L",
        company_name="Hikma Pharmaceuticals PLC",
        sources_dir=sources_dir,
        max_bodies=1,
    )
    assert result["note"] == "refetch_ir_presentation_sources"
    assert result["fetched"] >= 1
    summary = result["ir_presentation_metrics"]
    assert summary["mandatory"] is True
    assert summary["bridge_count"] >= 1
    saved = json.loads((sources_dir / "ir_presentation_metrics.json").read_text(encoding="utf-8"))
    assert saved["bridge_count"] >= 1
    ocf_bridges = [
        bridge
        for bridge in saved["bridges"]
        if bridge.get("bridge_type") == "operating_cash_flow_highlight"
    ]
    assert ocf_bridges
    by_label = {line["label"]: line["amount_millions"] for line in ocf_bridges[0]["lines"]}
    assert by_label["operating_cash_flow_current"] == 436.0
    assert by_label["operating_cash_flow_prior"] == 564.0


def test_builtin_ir_allowlist_includes_una_as_eng_20261011_01():
    """eng-20261011-01: UNA.AS unmeasured — empty IR allowlist blocked refetch (igc-20261005-02)."""
    from value_investor.research.filings import _BUILTIN_IR_URLS, fetch_filings_ir_allowlist

    urls = _BUILTIN_IR_URLS.get("UNA.AS") or []
    assert any("unilever-annual-report-and-accounts-2025" in url for url in urls)
    assert any("ir-q2-2025-full-announcement" in url for url in urls)
    rows = fetch_filings_ir_allowlist("UNA.AS")
    assert len(rows) >= 3
    assert all(row.get("source") == "ir_allowlist" for row in rows)
    assert len(fetch_filings_ir_allowlist("UNA")) >= 3


def test_fetch_filings_ir_allowlist_una_as_periods_eng_20261119_01():
    """eng-20261119-01: UNA.AS allowlist rows must classify annual + interim periods."""
    rows = fetch_filings_ir_allowlist("UNA.AS")
    assert len(rows) >= 4
    periods = {row["period"] for row in rows}
    assert "annual" in periods
    assert "interim" in periods
    q4 = next(row for row in rows if "ir-q4-2025-full-announcement" in row["url"])
    assert q4["period"] == "annual"


@patch("value_investor.research.filings._fetch_ir_allowlist_body")
def test_refetch_euro_filings_primary_bodies_una_as_unmeasured_eng_20261119_01(
    mock_fetch_body, tmp_path: Path
):
    """eng-20261119-01: euro primary bootstraps UNA.AS from zero filings via IR allowlist merge."""
    from value_investor.research.filings import refetch_euro_filings_primary_bodies

    body_text = (
        "Unilever PLC consolidated turnover operating profit free cash flow "
        "underlying earnings per share dividend " * 40
    )
    mock_fetch_body.return_value = (body_text, "pdf")
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    result = refetch_euro_filings_primary_bodies(
        filings_dir,
        ticker="UNA.AS",
        company_name="Unilever PLC",
        max_bodies=5,
    )
    ir = result.get("ir_allowlist") or {}
    merge = ir.get("merge") or {}
    assert merge.get("total_allowlist", 0) >= 4
    assert merge.get("added", 0) >= 4
    assert ir.get("attempted", 0) >= 1
    assert result.get("fetched", 0) >= 1
    assert result.get("with_body_after", 0) >= 1
    index_path = filings_dir / "filings_index.json"
    assert index_path.is_file()
    payload = json.loads(index_path.read_text(encoding="utf-8"))
    assert int(payload.get("summary", {}).get("total") or 0) >= 4
    assert any(row.get("has_body") for row in payload.get("filings") or [])


@patch("value_investor.research.filings._fetch_ir_allowlist_body")
def test_refetch_ir_allowlist_retries_una_as_unilever_unfetchable(mock_fetch_body, tmp_path: Path):
    """eng-20261120-01: UNA.AS unilever.com rows retry after prior ir_allowlist_fetch_failed."""
    from value_investor.research.filings import (
        _BUILTIN_IR_URLS,
        refetch_ir_allowlist_filing_bodies,
    )

    body_text = (
        "Unilever PLC consolidated turnover operating profit free cash flow "
        "underlying earnings per share dividend " * 40
    )
    mock_fetch_body.return_value = (body_text, "pdf")
    unilever_urls = [u for u in _BUILTIN_IR_URLS["UNA.AS"] if "unilever.com" in u]
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    filings: list[dict] = []
    for url in unilever_urls:
        digest = __import__("hashlib").sha256(url.encode("utf-8")).hexdigest()[:16]
        filings.append(
            {
                "id": f"ir_{digest}",
                "source": "ir_allowlist",
                "headline": f"IR allowlist document — {url.rsplit('/', 1)[-1]}",
                "url": url,
                "period": "interim",
                "has_body": False,
                "unfetchable": True,
                "unfetchable_reason": "ir_allowlist_fetch_failed",
            }
        )
    (filings_dir / "filings_index.json").write_text(
        json.dumps({"filings": filings, "summary": {"with_body": 0, "total": len(filings)}}),
        encoding="utf-8",
    )
    result = refetch_ir_allowlist_filing_bodies(
        filings_dir,
        "UNA.AS",
        company_name="Unilever PLC",
        max_bodies=5,
    )
    assert result["skipped_unfetchable"] == 0
    assert int(result.get("retry_cleared") or 0) == len(unilever_urls)
    assert result["attempted"] >= 1
    assert result["fetched"] >= 1
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    q4 = next(row for row in saved["filings"] if "ir-q4-2025-full-announcement" in row["url"])
    assert q4["period"] == "annual"
    assert all(row.get("unfetchable") is not True for row in saved["filings"])
    assert sum(1 for row in saved["filings"] if row.get("has_body")) >= 1


def test_builtin_ir_allowlist_una_as_sec_interim_eng_20261120_03():
    """eng-20261120-03: UNA.AS uses SEC half-year 6-K when unilever.com PDFs 403 (igc-20261005-02)."""
    from value_investor.research.filings import _BUILTIN_IR_URLS, fetch_filings_ir_allowlist

    urls = _BUILTIN_IR_URLS.get("UNA.AS") or []
    assert any("ul-20250630.htm" in url for url in urls)
    rows = fetch_filings_ir_allowlist("UNA.AS")
    assert len(rows) >= 5
    interim = next(row for row in rows if "ul-20250630.htm" in row["url"])
    assert interim["period"] == "interim"


def test_validate_ir_allowlist_sec_alias_title_gate_una_as_eng_20261120_03():
    """eng-20261120-03: SEC ul-* bodies pass title gate via issuer alias + extended sample."""
    from value_investor.research.filings import _validate_ir_allowlist_body_content

    url = "https://www.sec.gov/Archives/edgar/data/217410/000021741025000041/ul-20250630.htm"
    prefix = ("x" * 5900) + "Unilever PLC consolidated turnover operating profit "
    body = prefix + (" free cash flow earnings per share " * 80)
    row = {
        "id": "ir_86789d34ecfc20e1",
        "url": url,
        "period": "interim",
        "headline": "IR allowlist document — ul-20250630.htm",
    }
    valid, reason = _validate_ir_allowlist_body_content(row, body, ticker="UNA.AS")
    assert valid, reason


def test_unilever_pdf_fetch_sends_pdf_accept_eng_20261204_01():
    """eng-20261204-01: UNA.AS unilever.com PDFs 403 without Accept: application/pdf."""
    import urllib.error

    from value_investor.research.filings import _http_get, _ir_allowlist_fetch_headers

    q2 = "https://www.unilever.com/files/ir-q2-2025-full-announcement.pdf"
    annual = "https://www.unilever.com/files/unilever-annual-report-and-accounts-2025.pdf"
    q4 = "https://www.unilever.com/files/ir-q4-2025-full-announcement.pdf"
    for url in (q2, annual, q4):
        assert _ir_allowlist_fetch_headers(url)["Accept"] == "application/pdf,*/*"
    assert "Accept" not in _ir_allowlist_fetch_headers(
        "https://www.sec.gov/Archives/edgar/data/217410/000021741026000007/ul-20251231.htm"
    )
    assert "Accept" not in _ir_allowlist_fetch_headers("https://www.unilever.com/investors/")

    seen: dict[str, str | None] = {}

    def _capture(request, timeout=30):
        seen["accept"] = request.get_header("Accept")
        raise urllib.error.URLError("stop")

    with patch("urllib.request.urlopen", side_effect=_capture):
        with pytest.raises(urllib.error.URLError):
            _http_get(q2)

    assert seen["accept"] == "application/pdf,*/*"


def test_ir_allowlist_unfetchable_may_retry_sec_una_as_eng_20261120_03():
    """eng-20261120-03: stale SEC unfetchable flags on UNA.AS allowlist rows must retry."""
    from value_investor.research.filings import (
        _ir_allowlist_unfetchable_may_retry,
        fetch_filings_ir_allowlist,
    )

    allowlist_urls = {row["url"] for row in fetch_filings_ir_allowlist("UNA.AS")}
    sec_url = "https://www.sec.gov/Archives/edgar/data/217410/000021741025000041/ul-20250630.htm"
    row = {
        "source": "ir_allowlist",
        "url": sec_url,
        "has_body": False,
        "unfetchable": True,
        "unfetchable_reason": "ir_allowlist_fetch_failed",
    }
    assert _ir_allowlist_unfetchable_may_retry(
        row,
        allowlist_urls=allowlist_urls,
        ticker="UNA.AS",
    )


def test_sanitize_investegate_announcement_url_strips_br_suffix_eng_20261009_03():
    """eng-20261009-03: JD.L index row had %3Cbr%3E in Investegate href — refetch 0/3."""
    dirty = (
        "https://www.investegate.co.uk/announcement/rns/jd-sports-fashion--jd./"
        "jd-group-enters-mexico-with-grupo-axo-partnership/9780835%3Cbr%3E"
    )
    clean = _sanitize_investegate_announcement_url(dirty)
    assert clean.endswith("/9780835")
    assert "<br" not in clean.lower()
    assert "%3cbr" not in clean.lower()
    good = (
        "https://www.investegate.co.uk/announcement/rns/jd-sports-fashion--jd./"
        "jd-group-enters-mexico-with-grupo-axo-partnership/9780835"
    )
    assert _normalize_rns_document_url(dirty) == _normalize_rns_document_url(good)


def test_refetch_investegate_filing_bodies_jd_l_br_suffix_url(tmp_path, monkeypatch):
    """Malformed Investegate URL must be cleaned before body fetch (JD.L igc-20261009-01)."""
    from value_investor.research.filings import refetch_investegate_filing_bodies

    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    dirty_url = (
        "https://www.investegate.co.uk/announcement/rns/jd-sports-fashion--jd./"
        "jd-group-enters-mexico-with-grupo-axo-partnership/9780835%3Cbr%3E"
    )
    body = (
        "JD Sports Fashion plc Mexico partnership with Grupo Axo. "
        "JD Group takes first step into Mexico." + ("x" * 220)
    )
    index = {
        "ticker": "JD.L",
        "company_name": "JD Sports Fashion Plc",
        "filings": [
            {
                "id": "jd_br",
                "source": "investegate_resolved",
                "headline": "JD Group enters Mexico with Grupo Axo partnership",
                "published_at": "2026-10-08T06:02:58+00:00",
                "url": dirty_url,
                "period": "other",
                "has_body": False,
                "body_path": None,
                "priority": 0,
            }
        ],
    }
    (filings_dir / "filings_index.json").write_text(json.dumps(index), encoding="utf-8")
    monkeypatch.setattr(
        "value_investor.research.filings.enrich_filing_rows",
        lambda filings, **kwargs: list(filings),
    )

    def fake_fetch(url: str):
        clean = _sanitize_investegate_announcement_url(url)
        assert clean.endswith("/9780835")
        return body, None

    monkeypatch.setattr(
        "value_investor.research.filings._fetch_rns_filing_body_for_refetch",
        fake_fetch,
    )
    result = refetch_investegate_filing_bodies(
        filings_dir,
        ticker="JD.L",
        company_name="JD Sports Fashion Plc",
        max_bodies=2,
    )
    assert result["attempted"] == 1
    assert result["fetched"] == 1
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    assert saved["filings"][0]["has_body"] is True
    assert "%3Cbr%3E" not in saved["filings"][0]["url"]


def test_builtin_ir_allowlist_includes_kgf_l():
    """eng-20261015-03: ftse350 KGF.L intensive pin had empty IR allowlist (0 refetch)."""
    from value_investor.research.filings import _BUILTIN_IR_URLS, fetch_filings_ir_allowlist

    urls = _BUILTIN_IR_URLS.get("KGF.L") or []
    assert any("2526-annual-report-and-accounts.pdf" in url for url in urls)
    assert any("2026-half-year-results.pdf" in url for url in urls)
    assert any("half-year-results-presentation.pdf" in url for url in urls)
    assert all("kingfisher.com" in url for url in urls)
    rows = fetch_filings_ir_allowlist("KGF.L")
    assert len(rows) >= 3
    assert all(row.get("source") == "ir_allowlist" for row in rows)
    periods = {row.get("period") for row in rows}
    assert "annual" in periods
    assert "interim" in periods


def test_builtin_ir_allowlist_includes_jd_l():
    """eng-20261009-03: ftse350 JD.L intensive pin had empty IR allowlist (0 refetch)."""
    from value_investor.research.filings import _BUILTIN_IR_URLS, fetch_filings_ir_allowlist

    urls = _BUILTIN_IR_URLS.get("JD.L") or []
    assert any("2026-Annual-Report-and-Accounts.pdf" in url for url in urls)
    assert any("HY27-Results-Statement.pdf" in url for url in urls)
    assert any("Q2-trading-statement" in url for url in urls)
    assert all("jdplc.com" in url for url in urls)
    rows = fetch_filings_ir_allowlist("JD.L")
    assert len(rows) >= 4
    assert all(row.get("source") == "ir_allowlist" for row in rows)
    periods = {row.get("period") for row in rows}
    assert "annual" in periods
    assert "interim" in periods
    assert "trading_update" in periods


def test_builtin_ir_allowlist_includes_icg_l():
    """eng-20261019-01: ftse350 ICG.L intensive pin had empty IR allowlist (0 refetch)."""
    from value_investor.research.filings import _BUILTIN_IR_URLS, fetch_filings_ir_allowlist

    urls = _BUILTIN_IR_URLS.get("ICG.L") or []
    assert any("ICG-Annual-Report-and-Accounts-2026.pdf" in url for url in urls)
    assert any("ICG-FY26-results-presentation.pdf" in url for url in urls)
    assert any("ICG-H1-FY26-results-presentation" in url for url in urls)
    assert any("Q1_FY27-Trading-Statement" in url for url in urls)
    assert all("icgam.com" in url for url in urls)
    rows = fetch_filings_ir_allowlist("ICG.L")
    assert len(rows) >= 5
    assert all(row.get("source") == "ir_allowlist" for row in rows)
    periods = {row.get("period") for row in rows}
    assert "annual" in periods
    assert "interim" in periods
    assert "trading_update" in periods


def test_builtin_ir_allowlist_includes_igg_l():
    """eng-20261008-02: ftse350 IGG.L intensive pin had empty IR allowlist (0 refetch)."""
    from value_investor.research.filings import _BUILTIN_IR_URLS, fetch_filings_ir_allowlist

    urls = _BUILTIN_IR_URLS.get("IGG.L") or []
    assert any("annual-report-31-December-2025.pdf" in url for url in urls)
    assert any("ig-group-h1-2026-results-rns.pdf" in url for url in urls)
    assert all("iggroup.com" in url for url in urls)
    rows = fetch_filings_ir_allowlist("IGG.L")
    assert len(rows) >= 4
    assert all(row.get("source") == "ir_allowlist" for row in rows)
    periods = {row.get("period") for row in rows}
    assert "annual" in periods
    assert "interim" in periods


def test_fetch_filings_ir_allowlist_barc_l_ftse350_builtin(tmp_path: Path):
    """eng-20261106-01: BARC.L gap-closure had empty IR allowlist; seed home.barclays statutory PDFs."""
    allowlist_path = tmp_path / "empty_ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("BARC.L", path=allowlist_path)
    urls = {row["url"] for row in rows}
    assert len(rows) == 3
    assert any("Barclays-PLC-Annual-Report-2025.pdf" in url for url in urls)
    assert any("H126-Barclays-PLC-6-K.pdf" in url for url in urls)
    assert any("Q226-BPLC-Results-RA.pdf" in url for url in urls)
    assert all(row["source"] == "ir_allowlist" for row in rows)
    periods = {row["period"] for row in rows}
    assert "annual" in periods
    assert "interim" in periods


def test_fetch_filings_ir_allowlist_hln_l_ftse350_builtin(tmp_path: Path):
    """eng-20261224-02: HLN.L igc-20261224-01 had empty IR allowlist (gaps_remain_without_allowlist)."""
    allowlist_path = tmp_path / "empty_ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("HLN.L", path=allowlist_path)
    urls = {row["url"] for row in rows}
    assert len(rows) == 4
    assert "https://www.rns-pdf.londonstockexchange.com/rns/2433U_1-2026-2-24.pdf" in urls
    assert "https://www.rns-pdf.londonstockexchange.com/rns/4443O_1-2026-7-29.pdf" in urls
    assert (
        "https://www.sec.gov/Archives/edgar/data/1900304/000110465926027443/hln-20251231x20f.htm"
        in urls
    )
    assert all(row["source"] == "ir_allowlist" for row in rows)
    periods = {row["period"] for row in rows}
    assert "annual" in periods
    assert "interim" in periods
    assert "trading_update" in periods
    assert ir_allowlist_direct_eligible("HLN.L")


def test_builtin_ir_allowlist_includes_hoc_l():
    """eng-20261007-02: ftse350 HOC.L intensive pin had empty IR allowlist (0 refetch)."""
    from value_investor.research.filings import _BUILTIN_IR_URLS, fetch_filings_ir_allowlist

    urls = _BUILTIN_IR_URLS.get("HOC.L") or []
    assert any("hm-plc-2025-ara-for-website.pdf" in url for url in urls)
    assert any("2b_h1-2026_final.pdf" in url for url in urls)
    assert all("hochschildmining.com" in url for url in urls)
    rows = fetch_filings_ir_allowlist("HOC.L")
    assert len(rows) >= 4
    assert all(row.get("source") == "ir_allowlist" for row in rows)
    periods = {row.get("period") for row in rows}
    assert "annual" in periods
    assert "interim" in periods


def test_builtin_ir_allowlist_includes_kie_l_and_jmat_l():
    """eng-20261030-03: buy-tier KIE.L/JMAT.L had no filings index — seed kier.co.uk / matthey.com PDFs."""
    from value_investor.research.filings import _BUILTIN_IR_URLS, fetch_filings_ir_allowlist

    kie = _BUILTIN_IR_URLS.get("KIE.L") or []
    assert any("kier-ar2025.pdf" in url for url in kie)
    assert any("hy26-interim-results.pdf" in url for url in kie)
    assert all("kier.co.uk" in url for url in kie)
    kie_rows = fetch_filings_ir_allowlist("KIE.L")
    assert len(kie_rows) >= 3
    assert all(row.get("source") == "ir_allowlist" for row in kie_rows)
    assert any("kier-ar2025.pdf" in str(row.get("url") or "") for row in kie_rows)
    assert "interim" in {row.get("period") for row in kie_rows}

    jmat = _BUILTIN_IR_URLS.get("JMAT.L") or []
    assert any("jma014_full" in url for url in jmat)
    assert all("matthey.com" in url for url in jmat)
    jmat_rows = fetch_filings_ir_allowlist("JMAT.L")
    assert len(jmat_rows) >= 1
    assert all(row.get("source") == "ir_allowlist" for row in jmat_rows)


def test_builtin_ir_allowlist_includes_enq_l():
    """eng-20261025-05: ftse_smallcap ENQ.L had empty IR allowlist (ir_presentation_metrics gap)."""
    from value_investor.research.filings import _BUILTIN_IR_URLS, fetch_filings_ir_allowlist

    urls = _BUILTIN_IR_URLS.get("ENQ.L") or []
    assert any("50243_EnQuest_Annual_Report_2025.pdf" in url for url in urls)
    assert any("EnQuest_HY26_Results_Combined_vF.pdf" in url for url in urls)
    assert any("EnQuest_ARA25_RNS_vF.pdf" in url for url in urls)
    assert all("enquest.com" in url for url in urls)
    rows = fetch_filings_ir_allowlist("ENQ.L")
    assert len(rows) >= 4
    assert all(row.get("source") == "ir_allowlist" for row in rows)
    periods = {row.get("period") for row in rows}
    assert "annual" in periods
    assert "interim" in periods


def test_builtin_ir_allowlist_includes_cne_l():
    """eng-20261117-03: ftse_smallcap CNE.L buy-tier no_key_bodies — capricornenergy.com IR PDFs."""
    from value_investor.research.filings import _BUILTIN_IR_URLS, fetch_filings_ir_allowlist

    urls = _BUILTIN_IR_URLS.get("CNE.L") or []
    assert any("capricorn_ar25_final.pdf" in url for url in urls)
    assert any("capricorn-energy-ar-2024.pdf" in url for url in urls)
    assert any("interim-results-2026.pdf" in url for url in urls)
    assert all("capricornenergy.com" in url for url in urls)
    rows = fetch_filings_ir_allowlist("CNE.L")
    assert len(rows) == 3
    assert all(row.get("source") == "ir_allowlist" for row in rows)
    periods = {row.get("period") for row in rows}
    assert periods == {"annual", "interim"}


def test_builtin_ir_allowlist_includes_lsl_l():
    """eng-20261120-02: ftse_smallcap LSL.L buy-tier no_key_bodies — lslps.co.uk statutory AR PDFs."""
    from value_investor.research.filings import _BUILTIN_IR_URLS, fetch_filings_ir_allowlist

    urls = _BUILTIN_IR_URLS.get("LSL.L") or []
    assert any("Annual%20Report%202025.pdf" in url for url in urls)
    assert any("Annual%20report%202024.pdf" in url for url in urls)
    assert all("lslps.co.uk/uploads/media_file" in url for url in urls)
    rows = fetch_filings_ir_allowlist("LSL.L")
    assert len(rows) == 2
    assert all(row.get("source") == "ir_allowlist" for row in rows)
    assert all(row.get("period") == "annual" for row in rows)


def test_enq_l_fy_results_headline_classified_as_annual():
    """eng-20261025-05: Investegate FY RNS uses 'Results for the year ended' without 'full year'."""
    from value_investor.research.filings import classify_filing_period

    headline = "Results for the year ended 31 December 2025 and 2026 outlook"
    assert classify_filing_period(headline) == "annual"


def test_builtin_ir_allowlist_includes_ezj_l():
    """eng-20261102-01: ftse350 EZJ.L intensive pin had empty IR allowlist (0 refetch)."""
    from value_investor.research.filings import _BUILTIN_IR_URLS, fetch_filings_ir_allowlist

    urls = _BUILTIN_IR_URLS.get("EZJ.L") or []
    assert any("easyJetARA25_DIGITAL_sm.pdf" in url for url in urls)
    assert any("FY25-RNS.pdf" in url for url in urls)
    assert any("HY26-Combined-RNS-FINAL.pdf" in url for url in urls)
    assert all("q4cdn.com" in url for url in urls)
    rows = fetch_filings_ir_allowlist("EZJ.L")
    assert len(rows) >= 4
    assert all(row.get("source") == "ir_allowlist" for row in rows)
    periods = {row.get("period") for row in rows}
    assert "annual" in periods
    assert "interim" in periods


def test_builtin_ir_allowlist_includes_rkt_l():
    """eng-20261105-01: ftse350 RKT.L intensive pin had empty IR allowlist (0 refetch)."""
    from value_investor.research.filings import _BUILTIN_IR_URLS, fetch_filings_ir_allowlist

    urls = _BUILTIN_IR_URLS.get("RKT.L") or []
    assert any("Reckitt_Annual_Report_and_Accounts_2025" in url for url in urls)
    assert any("reckitt-fy-2025-results-announcement.pdf" in url for url in urls)
    assert any("reckitt-rns-hy-2025.pdf" in url for url in urls)
    assert any("Reckitt_RNS_H1_2026_Final_Signed.pdf" in url for url in urls)
    assert all("eu-assets.contentstack.com" in url for url in urls)
    rows = fetch_filings_ir_allowlist("RKT.L")
    assert len(rows) >= 5
    assert all(row.get("source") == "ir_allowlist" for row in rows)
    periods = {row.get("period") for row in rows}
    assert "annual" in periods
    assert "interim" in periods


def test_builtin_ir_allowlist_includes_g1a_de():
    """DAX spare unmeasured G1A.DE needs GEA Group IR seeds (empty discovery)."""
    from value_investor.research.filings import _BUILTIN_IR_URLS, fetch_filings_ir_allowlist

    urls = _BUILTIN_IR_URLS.get("G1A.DE") or []
    assert any("annual-report-2025-en.pdf" in url for url in urls)
    assert any("q2-26-half-yearly-statement" in url for url in urls)
    assert all("cdn.gea.com" in url for url in urls)
    rows = fetch_filings_ir_allowlist("G1A.DE")
    assert len(rows) >= 4
    assert all(row.get("source") == "ir_allowlist" for row in rows)
    assert len(fetch_filings_ir_allowlist("G1A")) >= 4


def test_esef_entity_aliases_include_oiz():
    from value_investor.research.filings import (
        _ESEF_ENTITY_SEARCH_ALIASES,
        _esef_entity_name_variants,
    )

    aliases = _ESEF_ENTITY_SEARCH_ALIASES.get("OIZ") or ()
    assert any("Origin Enterprises" in name for name in aliases)
    variants = _esef_entity_name_variants("Origin Enterprises plc", ticker="OIZ.IR")
    assert any("Origin Enterprises" in name for name in variants)


def test_esef_entity_aliases_include_g1a():
    from value_investor.research.filings import (
        _ESEF_ENTITY_SEARCH_ALIASES,
        _esef_entity_name_variants,
    )

    aliases = _ESEF_ENTITY_SEARCH_ALIASES.get("G1A") or ()
    assert any("GEA Group" in name for name in aliases)
    variants = _esef_entity_name_variants("GEA Group Aktiengesellschaft", ticker="G1A.DE")
    assert any("GEA Group" in name for name in variants)


def test_filter_misattributed_filings_drops_us_homonym_sec_rows():
    rows = [
        {
            "id": "bad",
            "source": "sec_edgar",
            "headline": "Dollar General Corp 10-K Annual Report",
            "form": "10-K",
        },
        {
            "id": "good",
            "source": "google_news_euro",
            "headline": "Vinci SA Full Year Results",
        },
    ]
    filtered = filter_misattributed_filings(
        rows,
        company_name="Vinci SA",
        ticker="DG.PA",
        regime="euro_filings",
    )
    assert [row["id"] for row in filtered] == ["good"]


def test_headline_relevant_to_issuer_rejects_vct_trust_for_victrex():
    """VCT.L (Victrex) must not match unrelated Venture Capital Trust RNS headlines."""
    reject = [
        'Foresight 4 VCT PLC (the "Company") - Investegate',
        "Albion Technology & General VCT PLC: Annual Financial Report",
        "ProVen VCT plc: Annual Financial Report - Investegate",
    ]
    accept = [
        "Victrex plc Preliminary Results",
        "Full Year Results - VCT",
        "Interim Management Statement - VCT",
    ]
    for headline in reject:
        assert headline_relevant_to_issuer(headline, "Victrex plc", "VCT.L") is False
    for headline in accept:
        assert headline_relevant_to_issuer(headline, "Victrex plc", "VCT.L") is True


def test_filter_misattributed_filings_drops_investegate_resolved_vct_trust():
    rows = [
        {
            "id": "noise",
            "source": "investegate_resolved",
            "headline": 'Foresight 4 VCT PLC (the "Company") - Investegate',
            "url": "https://www.investegate.co.uk/announcement/rns/foresight-enterprise-vct--ftf/x/6610520",
        },
        {
            "id": "good_direct",
            "source": "investegate_direct",
            "headline": "Annual Financial Report",
            "url": "https://www.investegate.co.uk/announcement/rns/victrex--vct/annual/1",
        },
        {
            "id": "good_resolved",
            "source": "investegate_resolved",
            "headline": "Victrex plc Trading Statement - Investegate",
            "url": "https://www.investegate.co.uk/announcement/rns/victrex--vct/trading/2",
        },
    ]
    filtered = filter_misattributed_filings(
        rows,
        company_name="Victrex plc",
        ticker="VCT.L",
        regime="uk_rns",
    )
    assert [row["id"] for row in filtered] == ["good_direct", "good_resolved"]


def test_refetch_investegate_prunes_vct_trust_noise_for_vct_l(tmp_path, monkeypatch):
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    index = {
        "filings": [
            {
                "id": "vct_noise",
                "source": "investegate_resolved",
                "headline": 'Foresight 4 VCT PLC (the "Company") - Investegate',
                "url": "https://www.investegate.co.uk/announcement/rns/foresight-enterprise-vct--ftf/x/6610520",
                "has_body": False,
            },
            {
                "id": "ch_gap",
                "source": "companies_house",
                "headline": "Companies House accounts — group",
                "url": "https://document-api.company-information.service.gov.uk/document/ch1",
                "document_metadata_url": "https://document-api.company-information.service.gov.uk/document/ch1",
                "has_body": False,
            },
        ]
    }
    (filings_dir / "filings_index.json").write_text(json.dumps(index), encoding="utf-8")
    monkeypatch.setattr(
        "value_investor.research.filings.enrich_filing_rows",
        lambda rows, **kwargs: list(rows),
    )
    monkeypatch.setattr(
        "value_investor.research.filings.fetch_filing_body",
        lambda url: None,
    )
    result = refetch_investegate_filing_bodies(
        filings_dir,
        ticker="VCT.L",
        company_name="Victrex plc",
        max_bodies=5,
    )
    assert result["misattributed_pruned"] == 1
    assert result["attempted"] == 0
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    assert [row["id"] for row in saved["filings"]] == ["ch_gap"]


def test_sanitize_filings_index_prunes_vct_l_vct_trust_rows(tmp_path):
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    index = {
        "filings": [
            {
                "id": "vct_noise",
                "source": "investegate_resolved",
                "headline": "ProVen VCT plc: Annual Financial Report - Investegate",
                "has_body": False,
            },
            {
                "id": "victrex",
                "source": "investegate_direct",
                "headline": "Annual Financial Report",
                "has_body": True,
                "body_path": str(filings_dir / "bodies" / "victrex.txt"),
            },
        ]
    }
    (filings_dir / "filings_index.json").write_text(json.dumps(index), encoding="utf-8")
    bodies_dir = filings_dir / "bodies"
    bodies_dir.mkdir()
    (bodies_dir / "victrex.txt").write_text(
        "Victrex plc annual results " + ("x" * 300), encoding="utf-8"
    )
    result = sanitize_filings_index(
        filings_dir,
        company_name="Victrex plc",
        ticker="VCT.L",
    )
    assert result["pruned"] == 1
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    assert [row["id"] for row in saved["filings"]] == ["victrex"]


def test_asx_markit_file_url():
    key = "2924-03107929-2A1682457"
    assert asx_markit_file_url(key).endswith(f"/file/{key}")


@patch("value_investor.research.filings._http_get")
def test_fetch_filings_asx_direct_accepts_bsl_style_results_without_issuer_tokens(mock_get):
    """Markit symbol-scoped rows without issuer tokens still index FY results packs."""
    payload = {
        "data": {
            "items": [
                {
                    "announcementType": "PERIODIC REPORTS",
                    "date": "2026-08-16T08:00:00.000Z",
                    "documentKey": "2924-03121440-3A698870",
                    "headline": "FY2026 Results Presentation",
                },
                {
                    "announcementType": "OTHER",
                    "date": "2026-09-04T08:00:00.000Z",
                    "documentKey": "2924-03132082-PS-6A1342316",
                    "headline": "S&P DJI Announces September 2026 Quarterly Rebalance",
                },
            ]
        }
    }
    mock_get.return_value = json.dumps(payload).encode("utf-8")
    rows = fetch_filings_asx_direct(company_name="BlueScope Steel Limited", ticker="BSL.AX")
    assert len(rows) == 1
    assert rows[0]["period"] == "annual"
    assert rows[0]["headline"] == "FY2026 Results Presentation"


@patch("value_investor.research.filings._http_get")
def test_fetch_filings_asx_direct_parses_markit_json(mock_get):
    payload = {
        "data": {
            "items": [
                {
                    "announcementType": "PERIODIC REPORTS",
                    "date": "2026-02-26T08:00:00.000Z",
                    "documentKey": "2924-03107929-2A1682457",
                    "headline": "Worley Half Year 2026 Results",
                    "isPriceSensitive": True,
                },
                {
                    "announcementType": "ISSUED CAPITAL",
                    "date": "2026-07-01T05:45:06.000Z",
                    "documentKey": "2924-03106455-2A1681295",
                    "headline": "Notification of cessation of securities - WOR",
                },
            ]
        }
    }
    mock_get.return_value = json.dumps(payload).encode("utf-8")
    rows = fetch_filings_asx_direct(company_name="Worley Limited", ticker="WOR.AX")
    assert len(rows) == 1
    assert rows[0]["source"] == "asx_direct"
    assert rows[0]["period"] == "interim"
    assert rows[0]["url"] == asx_markit_file_url("2924-03107929-2A1682457")


@patch("value_investor.research.filings._http_get")
def test_fetch_filings_esef_direct_parses_xbrl_api(mock_get):
    entity_payload = {
        "data": [
            {
                "attributes": {
                    "name": "SAP SE",
                    "identifier": "529900D6BF99LW9R2E68",
                }
            }
        ]
    }
    filings_payload = {
        "data": [
            {
                "attributes": {
                    "period_end": "2024-12-31",
                    "report_url": "/529900/example/reports/sap-2024.xhtml",
                }
            }
        ]
    }

    def _fake_get(url: str, **kwargs):
        if "/entities?" in url:
            return json.dumps(entity_payload).encode("utf-8")
        return json.dumps(filings_payload).encode("utf-8")

    mock_get.side_effect = _fake_get
    rows = fetch_filings_esef_direct(company_name="SAP SE", ticker="SAP.DE")
    assert len(rows) == 1
    assert rows[0]["source"] == "esef_direct"
    assert rows[0]["url"].endswith("sap-2024.xhtml")
    assert rows[0]["period"] == "annual"


@patch("value_investor.research.filings._http_get")
def test_fetch_filings_esef_direct_june_fy_is_annual_and_package_date_wins(mock_get):
    """Pernod Ricard June year-end is an annual. A mis-foldered package uses its filename date."""
    entity_payload = {
        "data": [{"attributes": {"name": "Pernod Ricard SA", "identifier": "549300IL1YHF0LU8CW66"}}]
    }
    filings_payload = {
        "data": [
            {
                "attributes": {
                    "period_end": "2026-06-30",
                    "report_url": (
                        "/549300IL1YHF0LU8CW66/2026-06-30/ESEF/FR/0/"
                        "pernod-ricard-2026-06-30-en/reports/pernod-ricard-2026-06-30-en.xhtml"
                    ),
                }
            },
            {
                "attributes": {
                    "period_end": "2025-12-31",
                    "report_url": (
                        "/549300QRPSGOJRPUFO80/2025-12-31/ESEF/BE/0/"
                        "mele-2024-12-31-nl/reports/mele-2024-12-31-nl.xhtml"
                    ),
                }
            },
            {
                "attributes": {
                    "period_end": "2024-12-31",
                    "report_url": (
                        "/549300QRPSGOJRPUFO80/2024-12-31/ESEF/BE/1/"
                        "mele-2024-12-31-en/reports/mele-2024-12-31-en.xhtml"
                    ),
                }
            },
        ]
    }

    def _fake_get(url: str, **kwargs):
        if "/entities?" in url:
            return json.dumps(entity_payload).encode("utf-8")
        return json.dumps(filings_payload).encode("utf-8")

    mock_get.side_effect = _fake_get
    rows = fetch_filings_esef_direct(
        company_name="Pernod Ricard SA",
        ticker="RI.PA",
        lookback_days=2000,
        official_annual_floor=3,
        now=datetime(2026, 12, 12, tzinfo=UTC),
    )
    by_end = {row["period_end"]: row for row in rows}
    assert set(by_end) == {"2026-06-30", "2024-12-31"}
    assert by_end["2026-06-30"]["period"] == "annual"
    assert by_end["2024-12-31"]["url"].endswith("mele-2024-12-31-en.xhtml")
    assert by_end["2024-12-31"]["period"] == "annual"


def test_apply_headline_period_keeps_esef_year_end_when_body_lacks_annual_word():
    """ESEF iXBRL extracts often omit the word annual; the package is still annual.

    A June or September period-end is a fiscal year-end (Pernod Ricard FY ends
    30 June), not an interim. Only an explicit interim or half-year marker
    consults the month.
    """
    row = {
        "source": "esef_direct",
        "headline": "ESEF report period end 2025-12-31",
        "summary": "ESEF report period end 2025-12-31",
        "category": "ESEF",
        "period": "other",
        "period_end": "2025-12-31",
        "url": "https://filings.xbrl.org/724500XYIJUGXAA5QD70/2025-12-31/ESEF/NL/0/akzonobel.xhtml",
    }
    body = (
        "Consolidated statement of comprehensive income 134 "
        "Consolidated balance sheet 135 Consolidated statement of cash flows 136"
    )
    updated = _apply_headline_period(row, body_snippet=body)
    assert updated["period"] == "annual"
    assert updated["entity_type"] == "consolidated"

    pernod = {
        **row,
        "headline": "ESEF report period end 2026-06-30",
        "summary": "ESEF report period end 2026-06-30",
        "period_end": "2026-06-30",
        "url": (
            "https://filings.xbrl.org/549300IL1YHF0LU8CW66/2026-06-30/ESEF/FR/0/"
            "pernod-ricard-2026-06-30-en/reports/pernod-ricard-2026-06-30-en.xhtml"
        ),
    }
    assert _apply_headline_period(pernod, body_snippet=body)["period"] == "annual"
    september = {
        **pernod,
        "headline": "ESEF report period end 2026-09-30",
        "summary": "ESEF report period end 2026-09-30",
        "period_end": "2026-09-30",
    }
    assert _apply_headline_period(september)["period"] == "annual"

    half_year = {
        **pernod,
        "headline": "ESEF half-year report period end 2026-06-30",
        "summary": "ESEF half-year report period end 2026-06-30",
    }
    assert _apply_headline_period(half_year)["period"] == "interim"
    marked_december = {
        **row,
        "headline": "ESEF interim report period end 2025-12-31",
        "summary": "ESEF interim report period end 2025-12-31",
    }
    assert _apply_headline_period(marked_december)["period"] == "annual"
    assert _apply_headline_period({**row, "period_end": ""})["period"] == "other"


def test_reconcile_esef_rows_drops_misdated_language_duplicate():
    """MELE.BR's 2025-12-31 folder holds the FY2024 Dutch package filename."""
    from value_investor.research.filings import _reconcile_esef_rows

    english = {
        "id": "en2024",
        "source": "esef_direct",
        "headline": "ESEF report period end 2024-12-31",
        "summary": "ESEF report period end 2024-12-31",
        "published_at": "2024-12-31T00:00:00+00:00",
        "url": (
            "https://filings.xbrl.org/549300QRPSGOJRPUFO80/2024-12-31/ESEF/BE/1/"
            "mele-2024-12-31-en/reports/mele-2024-12-31-en.xhtml"
        ),
        "period": "annual",
        "period_end": "2024-12-31",
        "has_body": True,
        "body_path": "bodies/en.txt",
    }
    dutch_misdated = {
        "id": "nl2024",
        "source": "esef_direct",
        "headline": "ESEF report period end 2025-12-31",
        "summary": "ESEF report period end 2025-12-31",
        "published_at": "2025-12-31T00:00:00+00:00",
        "url": (
            "https://filings.xbrl.org/549300QRPSGOJRPUFO80/2025-12-31/ESEF/BE/0/"
            "mele-2024-12-31-nl/reports/mele-2024-12-31-nl.xhtml"
        ),
        "period": "annual",
        "period_end": "2025-12-31",
        "has_body": True,
        "body_path": "bodies/nl.txt",
    }
    rows = _reconcile_esef_rows([dutch_misdated, english])
    assert [row["id"] for row in rows] == ["en2024"]
    assert rows[0]["period_end"] == "2024-12-31"
    assert rows[0]["has_body"] is True


@patch("value_investor.research.filings._sec_edgar_supplement_allowed", return_value=False)
@patch("value_investor.research.filings.fetch_filings_euro_news", return_value=[])
@patch("value_investor.research.filings.fetch_filings_investegate_company", return_value=[])
@patch("value_investor.research.filings.fetch_filings_belgium_official", return_value=[])
@patch("value_investor.research.filings.fetch_filing_body", return_value=None)
@patch("value_investor.research.filings.fetch_filings_esef_direct")
@patch("value_investor.research.filings.fetch_filings_ir_allowlist", return_value=[])
def test_ingest_filings_keeps_esef_year_end_period_annual(
    _mock_ir,
    mock_esef,
    _mock_body,
    _mock_belgium,
    _mock_investegate,
    _mock_news,
    _mock_sec,
    tmp_path: Path,
):
    mock_esef.return_value = [
        {
            "id": "esefakza2025",
            "source": "esef_direct",
            "headline": "ESEF report period end 2025-12-31",
            "published_at": "2025-12-31T00:00:00+00:00",
            "url": "https://filings.xbrl.org/724500XYIJUGXAA5QD70/2025-12-31/ESEF/NL/0/akzonobel.xhtml",
            "period": "annual",
            "period_end": "2025-12-31",
            "category": "ESEF",
            "summary": "ESEF report period end 2025-12-31",
            "has_body": False,
        }
    ]
    meta = ingest_filings(
        ticker="AKZA.AS",
        company_name="Akzo Nobel N.V.",
        sources_dir=tmp_path,
        market="aex",
    )
    index = json.loads(Path(meta["filings_index_path"]).read_text(encoding="utf-8"))
    esef_rows = [row for row in index["filings"] if row.get("source") == "esef_direct"]
    assert esef_rows
    assert esef_rows[0]["period"] == "annual"
    annual = (index.get("summary") or {}).get("period_coverage", {}).get("annual") or {}
    assert int(annual.get("total") or 0) >= 1


def test_resolve_sec_cik_uses_fallback_when_company_tickers_unreachable(monkeypatch):
    """Dual-listed alias resolution must survive SEC company_tickers.json outages."""
    import value_investor.research.filings as filings_mod

    monkeypatch.setattr(filings_mod, "_sec_ticker_cik_cache", None)

    def _blocked(*args, **kwargs):
        raise OSError("SEC blocked")

    monkeypatch.setattr(filings_mod, "_http_get", _blocked)
    assert resolve_sec_cik("GIB-A") is not None
    assert _sec_edgar_supplement_allowed("SHELL.AS", "Shell plc") is True


def test_resolve_sec_cik_euro_depth_dual_listed_aliases():
    assert resolve_sec_cik("SHELL") == resolve_sec_cik("SHEL")
    assert resolve_sec_cik("NOVN") == resolve_sec_cik("NVS")
    assert resolve_sec_cik("LOGN") == resolve_sec_cik("LOGI")


def test_resolve_sec_cik_tsx60_gib_a_alias():
    """Yahoo class-share GIB-A must resolve to NYSE GIB (CGI Inc.)."""
    assert resolve_sec_cik("GIB-A") == resolve_sec_cik("GIB")
    assert resolve_sec_cik("GIB-A") is not None


def test_sec_edgar_supplement_allowed_tsx60_cgi():
    assert _sec_edgar_supplement_allowed("GIB-A.TO", "CGI Inc.") is True
    assert _sec_edgar_supplement_allowed("GIB-A.TO", "Carnival Corporation") is False


def test_google_news_symbol_clause_quotes_tsx_class_share():
    clause = _google_news_symbol_clause("GIB-A.TO")
    assert '"GIB-A.TO"' in clause
    assert '"GIB-A"' in clause
    assert "GIB" in clause
    assert "GIB-A" in clause
    # Unquoted GIB-A would be Google NOT-A and drop almost every CGI hit.
    assert " OR GIB-A" not in clause
    assert _google_news_symbol_clause("AEM.TO") == '"AEM.TO" OR AEM'


@patch("value_investor.research.filings.fetch_filings_google_news", return_value=[])
def test_fetch_filings_tsx_news_quotes_class_share_epic(mock_news):
    from value_investor.research.filings import fetch_filings_tsx_news

    fetch_filings_tsx_news(company_name="CGI Inc.", ticker="GIB-A.TO")
    query = mock_news.call_args.kwargs["query"]
    assert '"GIB-A"' in query
    assert "CGI Inc." in query
    assert " OR GIB-A " not in query


def test_sec_edgar_supplement_allowed_euro_depth_representatives():
    assert _sec_edgar_supplement_allowed("SHELL.AS", "Shell plc") is True
    assert _sec_edgar_supplement_allowed("NOVN.SW", "Novartis AG") is True
    assert _sec_edgar_supplement_allowed("ABI.BR", "Anheuser-Busch InBev SA/NV") is True
    assert _sec_edgar_supplement_allowed("LOGN.SW", "Logitech International SA") is True
    assert _sec_edgar_supplement_allowed("C5H.IR", "CRH plc") is True
    assert _sec_edgar_supplement_allowed("C5H.IR", "Cairn Homes plc") is False


def test_fetch_filings_ir_allowlist_shell_as_inherits_shel_l(tmp_path: Path):
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("SHELL.AS", path=allowlist_path)
    assert rows
    assert all(row["source"] == "ir_allowlist" for row in rows)
    assert any("sec.gov" in row["url"] for row in rows)


def test_fetch_filings_ir_allowlist_euro_depth_belgian_builtins(tmp_path: Path):
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    for ticker in ("ACKB.BR", "UMI.BR", "MELE.BR"):
        rows = fetch_filings_ir_allowlist(ticker, path=allowlist_path)
        assert rows, ticker
        assert all(row["source"] == "ir_allowlist" for row in rows)


def test_mele_fy2025_annual_report_is_annual_consolidated(tmp_path: Path):
    """The group annual report is annual and consolidated; the parent statutory PDF is not."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")
    rows = fetch_filings_ir_allowlist("MELE.BR", path=allowlist_path)
    annual = next(row for row in rows if row["url"].endswith("2025-annual-report-melexis-en.pdf"))
    tagged = _apply_headline_period(annual)
    assert tagged["period"] == "annual"
    assert tagged["entity_type"] == "consolidated"
    statutory = next(row for row in rows if "statutory-report" in row["url"])
    assert _apply_headline_period(statutory)["period"] == "other"


def test_fetch_filings_ir_allowlist_euro_depth_ackb_br_builtins(tmp_path: Path):
    """Regression: ACKB.BR thin/parked — avh.be annual + VFB regulated H1 2025 press release."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("ACKB.BR", path=allowlist_path)
    assert len(rows) == 2
    assert all(row["source"] == "ir_allowlist" for row in rows)
    urls = [row["url"] for row in rows]
    assert any("avh.be" in url and "annualreport" in url for url in urls)
    assert any("vfb.be" in url and "halfjaar" in url for url in urls)
    assert {row["period"] for row in rows} == {"annual", "interim"}


def test_fetch_filings_ir_allowlist_euro_depth_aed_br_builtins(tmp_path: Path):
    """Regression: AED.BR unmeasured when ESEF/news miss — IR allowlist seeds indexes."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("AED.BR", path=allowlist_path)
    assert rows
    assert all(row["source"] == "ir_allowlist" for row in rows)
    assert any("aedifica.eu" in row["url"] for row in rows)
    assert all(row["period"] == "annual" for row in rows)


def test_fetch_filings_ir_allowlist_solb_br_eng_20261018_04(tmp_path: Path):
    """eng-20261018-04: SOLB.BR bel20 unmeasured — empty IR allowlist blocked refetch (igc-20260929-06)."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("SOLB.BR", path=allowlist_path)
    assert len(rows) == 3
    assert all(row["source"] == "ir_allowlist" for row in rows)
    urls = [row["url"] for row in rows]
    assert any("Solvay_Annual%20Integrated%20Report_2025" in url for url in urls)
    assert any("2026Q2_Financialreport_EN" in url for url in urls)
    assert any("2026Q1_Financialreport_EN" in url for url in urls)
    periods = {row["period"] for row in rows}
    assert periods == {"annual", "interim"}
    assert len(fetch_filings_ir_allowlist("SOLB", path=allowlist_path)) == 3


def test_fetch_filings_ir_allowlist_aed_br_resolves_on_base_symbol(tmp_path: Path):
    """Builtin IR URLs keyed as AED.BR must resolve when lookup uses base symbol AED."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("AED", path=allowlist_path)
    assert len(rows) == 2
    assert all("aedifica.eu" in row["url"] for row in rows)


def test_ir_allowlist_period_classifies_belgian_ra_pack_as_annual():
    from value_investor.research.filings import _ir_allowlist_period_from_url

    assert (
        _ir_allowlist_period_from_url(
            "https://www.eqs-news.com/media/document/b1126fe6-ed3f-4d89-8d25-6c6d0e5aef50/assets/DE000DTR0CK8-JA-2025-EQ-E-00.pdf"
        )
        == "annual"
    )
    assert (
        _ir_allowlist_period_from_url(
            "https://aedifica.eu/wp-content/uploads/2026/03/AEDIFICA-RA25_EN_2026-03-24b.pdf"
        )
        == "annual"
    )
    assert (
        _ir_allowlist_period_from_url(
            "https://aedifica.eu/wp-content/uploads/2026/02/AED_CP2026_EN_FY-2025_2026-02-12d_BB.pdf"
        )
        == "annual"
    )
    assert (
        _ir_allowlist_period_from_url(
            "https://www.sec.gov/Archives/edgar/data/1061574/000119312525322911/d88305d40f.htm"
        )
        == "annual"
    )
    assert (
        _ir_allowlist_period_from_url(
            "https://report.basf.com/2025/en/_assets/downloads/full-basf-report-2025-basf-ar25.pdf"
        )
        == "annual"
    )


def test_classify_rns_headline_ir_allowlist_prefix_is_not_interim():
    """FCA code IR means interim results; 'IR allowlist document' must not."""
    assert (
        classify_rns_headline("IR allowlist document — AEDIFICA-RA25_EN_2026-03-24b.pdf")
        != "interim"
    )
    assert classify_rns_headline("IR") == "interim"


def test_apply_headline_period_keeps_aedifica_ir_annual_despite_body_comparatives():
    """Regression: RA25 / FY-2025 IR PDFs were flipped to interim after body extract."""
    ra_row = {
        "source": "ir_allowlist",
        "headline": "IR allowlist document — AEDIFICA-RA25_EN_2026-03-24b.pdf",
        "url": "https://aedifica.eu/wp-content/uploads/2026/03/AEDIFICA-RA25_EN_2026-03-24b.pdf",
        "period": "annual",
        "category": "ir_allowlist",
        "summary": "Manual IR/results URL from docs/data/research_ir_urls.json",
    }
    fy_row = {
        "source": "ir_allowlist",
        "headline": "IR allowlist document — AED_CP2026_EN_FY-2025_2026-02-12d_BB.pdf",
        "url": "https://aedifica.eu/wp-content/uploads/2026/02/AED_CP2026_EN_FY-2025_2026-02-12d_BB.pdf",
        "period": "annual",
        "category": "ir_allowlist",
        "summary": "Manual IR/results URL from docs/data/research_ir_urls.json",
    }
    body = (
        "Aedifica annual report 2025. Like-for-like rental growth in H1 and Q4 "
        "comparatives. Interim dividend paid in May. Half-year results discussed "
        "in the financial review. Valuation increased 0.5% in Q4."
    )
    assert _apply_headline_period(ra_row, body_snippet=body)["period"] == "annual"
    assert _apply_headline_period(fy_row, body_snippet=body)["period"] == "annual"


def test_merge_ir_allowlist_filings_bootstraps_empty_aed_br_index(tmp_path: Path):
    """Empty filings_index.json must gain IR rows so unmeasured tickers become measurable."""
    from value_investor.research.filings import merge_ir_allowlist_filings

    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    (filings_dir / "filings_index.json").write_text(
        json.dumps({"filings": [], "summary": {"total": 0, "with_body": 0}}),
        encoding="utf-8",
    )

    meta = merge_ir_allowlist_filings("AED.BR", filings_dir)
    assert meta["added"] == 2
    assert meta["total_allowlist"] == 2

    payload = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    assert int(payload["summary"]["total"]) == 2
    assert payload["sources_used"] == ["ir_allowlist"]
    assert all(row["period"] == "annual" for row in payload["filings"])


def test_fetch_filings_ir_allowlist_euro_depth_assa_b_st_builtins(tmp_path: Path):
    """Regression: ASSA-B.ST zero-body — English IR PDF alongside Swedish ESEF."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("ASSA-B.ST", path=allowlist_path)
    assert rows
    assert all(row["source"] == "ir_allowlist" for row in rows)
    assert any("assaabloy.com" in row["url"] for row in rows)


def test_fetch_filings_ir_allowlist_euro_depth_apam_as_builtins(tmp_path: Path):
    """Regression: APAM.AS awaiting_periodic_report — aperam.com FY2025 annual PDF."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("APAM.AS", path=allowlist_path)
    assert len(rows) == 1
    assert all(row["source"] == "ir_allowlist" for row in rows)
    assert rows[0]["period"] == "annual"
    assert "aperam.com" in rows[0]["url"]
    assert "AnnualReport_2025" in rows[0]["url"]


def test_fetch_filings_ir_allowlist_euro_depth_adyen_as_builtins(tmp_path: Path):
    """eng-20261002-02: ADYEN.AS euro_depth awaiting_periodic_report — brand.adyen.com FY + H1 PDFs."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("ADYEN.AS", path=allowlist_path)
    assert len(rows) == 3
    assert all(row["source"] == "ir_allowlist" for row in rows)
    urls = [row["url"] for row in rows]
    assert all("brand.adyen.com/api/asset" in url for url in urls)
    assert sum(1 for row in rows if row["period"] == "annual") == 2
    assert sum(1 for row in rows if row["period"] == "interim") == 1


@pytest.mark.skip(
    reason=(
        "brand.adyen.com Frontify download API 404s the seeded FY2025 annual "
        "asset (IR HTML still cites the same slug)."
    )
)
def test_parked_source_hunter_adyen_as_euro_depth_fy2025_annual_live():
    """eng-20261002-02: ADYEN.AS has live brand.adyen.com FY2025 annual report PDF."""
    assert "ADYEN.AS" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("ADYEN.AS")
    annual_2025 = next(
        row
        for row in rows
        if row["period"] == "annual" and "DEcCEo4XPo3eDfzj-fjMZ366g2pQkuoZMPARCHC5BoE" in row["url"]
    )
    body = _live_fetch_filing_body(annual_2025["url"], min_len=5000)
    valid, reason = _validate_ir_allowlist_body_content(annual_2025, body, ticker="ADYEN.AS")
    assert valid, reason


@pytest.mark.skip(
    reason=(
        "brand.adyen.com Frontify download API 404s the seeded FY2024 annual "
        "asset (IR HTML still cites the same slug)."
    )
)
def test_parked_source_hunter_adyen_as_euro_depth_fy2024_annual_live():
    """eng-20261002-02: ADYEN.AS has live brand.adyen.com FY2024 annual report PDF."""
    assert "ADYEN.AS" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("ADYEN.AS")
    annual_2024 = next(
        row
        for row in rows
        if row["period"] == "annual" and "kj44Bpqibw5DHCvRHFCwtnzOuM88_WWzAKJ1odHfCfY" in row["url"]
    )
    body = _live_fetch_filing_body(annual_2024["url"])
    assert body and len(body) > 5000
    assert "2024" in body[:2000]
    assert "Annual Report" in body
    valid, reason = _validate_ir_allowlist_body_content(annual_2024, body, ticker="ADYEN.AS")
    assert valid, reason


@pytest.mark.skip(
    reason=(
        "brand.adyen.com Frontify download API 404s the seeded H1 2026 interim "
        "asset (IR HTML still cites the same slug)."
    )
)
def test_parked_source_hunter_adyen_as_euro_depth_h1_2026_interim_live():
    """eng-20261002-02: ADYEN.AS interim allowlist uses brand.adyen.com H1 2026 letter PDF."""
    rows = fetch_filings_ir_allowlist("ADYEN.AS")
    interim = next(row for row in rows if row["period"] == "interim")
    assert "XGlhBkieVPoOb5QUYl1kHKT87C66iBYXjr2Pk52kHIE" in interim["url"]
    body = _live_fetch_filing_body(interim["url"])
    assert body and len(body) > 5000
    assert "first half of 2026" in body.lower()
    valid, reason = _validate_ir_allowlist_body_content(interim, body, ticker="ADYEN.AS")
    assert valid, reason


def test_fetch_filings_ir_allowlist_euro_depth_prx_as_builtins(tmp_path: Path):
    """eng-20261015-01: PRX.AS awaiting_periodic_report — prosus.com FY2025/FY2026 annual + HY2026 FS."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("PRX.AS", path=allowlist_path)
    assert len(rows) == 3
    assert all(row["source"] == "ir_allowlist" for row in rows)
    urls = [row["url"] for row in rows]
    assert all("prosus.com" in url for url in urls)
    assert sum(1 for row in rows if row["period"] == "annual") == 2
    assert sum(1 for row in rows if row["period"] == "interim") == 1
    assert any("fy2026-annual-report.pdf" in url for url in urls)
    assert any("hy2026-summary-consolidated-financial-statements.pdf" in url for url in urls)


def test_parked_source_hunter_prx_as_euro_depth_has_fetchable_ir():
    """eng-20261015-01: PRX.AS has live prosus.com FY2026 statutory annual report PDF."""
    assert "PRX.AS" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("PRX.AS")
    annual_fy26 = next(
        row
        for row in rows
        if row["period"] == "annual" and "fy2026-annual-report.pdf" in row["url"]
    )
    body = _live_fetch_filing_body(annual_fy26["url"])
    assert body and len(body) > 5000
    assert "Annual" in body
    valid, reason = _validate_ir_allowlist_body_content(annual_fy26, body, ticker="PRX.AS")
    assert valid, reason


def test_fetch_filings_ir_allowlist_aex_kpn_as_builtins(tmp_path: Path):
    """eng-20261225-01: KPN.AS — filings.xbrl.org ESEF annuals (q4cdn/ir.kpn block cloud IPs)."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("KPN.AS", path=allowlist_path)
    assert len(rows) == 2
    assert all(row["source"] == "ir_allowlist" for row in rows)
    urls = [row["url"] for row in rows]
    assert all("filings.xbrl.org" in url for url in urls)
    assert sum(1 for row in rows if row["period"] == "annual") == 2


def test_kpn_as_builtin_esef_urls_use_koninklijke_kpn_lei():
    """eng-20261225-01: KPN.AS ESEF allowlist pins LEI 549300YO0JZHAL7FVP81 (Koninklijke KPN N.V.)."""
    from value_investor.research.filings import _ESEF_ENTITY_SEARCH_ALIASES

    kpn_aliases = _ESEF_ENTITY_SEARCH_ALIASES["KPN.AS"]
    assert any("koninklijke kpn" in alias.lower() for alias in kpn_aliases)
    urls = fetch_filings_ir_allowlist("KPN.AS")
    assert urls
    assert all("549300YO0JZHAL7FVP81" in row["url"] for row in urls)
    assert all("filings.xbrl.org" in row["url"] for row in urls)


def test_parked_source_hunter_kpn_as_aex_has_fetchable_ir():
    """eng-20261225-01: KPN.AS has live ESEF FY2025 annual xhtml on filings.xbrl.org."""
    assert "KPN.AS" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("KPN.AS")
    annual_2025 = next(
        row for row in rows if row["period"] == "annual" and "2025-12-31" in row["url"]
    )
    body = _live_fetch_filing_body(annual_2025["url"], min_len=5000)
    valid, reason = _validate_ir_allowlist_body_content(annual_2025, body, ticker="KPN.AS")
    assert valid, reason


def test_fetch_filings_ir_allowlist_aex_mt_as_builtins_eng_20261017_10(tmp_path: Path):
    """eng-20261017-10: MT.AS unfetchable_iwb — SEC FY2025 20-F + H1 2026 half-year 6-K exhibit."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("MT.AS", path=allowlist_path)
    assert len(rows) == 2
    assert all(row["source"] == "ir_allowlist" for row in rows)
    urls = [row["url"] for row in rows]
    assert any(url.endswith("mt-20251231.htm") for url in urls)
    assert any("arcelormittalform6-kjuly30.htm" in url for url in urls)
    assert sum(1 for row in rows if row["period"] == "annual") == 1
    assert sum(1 for row in rows if row["period"] == "interim") == 1


def test_parked_source_hunter_mt_as_aex_has_fetchable_ir():
    """eng-20261017-10: MT.AS has live SEC FY2025 20-F and H1 2026 half-year 6-K bodies."""
    assert "MT.AS" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("MT.AS")
    annual = next(
        row for row in rows if row["period"] == "annual" and row["url"].endswith("mt-20251231.htm")
    )
    body = _live_fetch_filing_body(annual["url"])
    assert len(body) > 5000
    assert "form 20-f" in body.lower() or "annual report" in body.lower()
    valid, reason = _validate_ir_allowlist_body_content(annual, body, ticker="MT.AS")
    assert valid, reason


def test_fetch_filings_ir_allowlist_aex_asml_as_builtins_eng_20261020_01(tmp_path: Path):
    """eng-20261020-01: ASML.AS unfetchable_iwb — SEC FY2025 20-F replaces JS-only annual-report hub."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("ASML.AS", path=allowlist_path)
    assert len(rows) == 1
    assert all(row["source"] == "ir_allowlist" for row in rows)
    assert rows[0]["url"].endswith("asml-20251231.htm")
    assert rows[0]["period"] == "annual"


def test_parked_source_hunter_asml_as_aex_has_fetchable_ir():
    """eng-20261020-01: ASML.AS has live SEC FY2025 20-F body via canonicalized IR allowlist."""
    assert "ASML.AS" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("ASML.AS")
    annual = next(
        row
        for row in rows
        if row["period"] == "annual" and row["url"].endswith("asml-20251231.htm")
    )
    body = _live_fetch_filing_body(annual["url"])
    assert len(body) > 5000
    assert "form 20-f" in body.lower() or "annual report" in body.lower()
    valid, reason = _validate_ir_allowlist_body_content(annual, body, ticker="ASML.AS")
    assert valid, reason


def test_fetch_filings_ir_allowlist_aex_asm_as_builtins_eng_20261021_02(tmp_path: Path):
    """eng-20261021-02: ASM.AS awaiting_periodic_report — asm.com FY2025 annual + H1 2025 interim PDFs."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("ASM.AS", path=allowlist_path)
    assert len(rows) == 2
    assert all(row["source"] == "ir_allowlist" for row in rows)
    urls = [row["url"] for row in rows]
    assert all(url.startswith("https://www.asm.com/media/") for url in urls)
    assert any("asm-2025-annual-report.pdf" in url for url in urls)
    assert any("statutory-interim-report-2025-text.pdf" in url for url in urls)
    assert sum(1 for row in rows if row["period"] == "annual") == 1
    assert sum(1 for row in rows if row["period"] == "interim") == 1


def test_fetch_filings_ir_allowlist_aex_shell_as_builtins_eng_20261103_01(tmp_path: Path):
    """eng-20261103-01: SHELL.AS unfetchable_iwb — SEC FY2025 20-F + Q1 2026 quarterly 6-K."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("SHELL.AS", path=allowlist_path)
    assert len(rows) >= 2
    assert all(row["source"] == "ir_allowlist" for row in rows)
    urls = [row["url"] for row in rows]
    assert any(url.endswith("shel-20251231.htm") for url in urls)
    assert any("shellq120266-k.htm" in url for url in urls)
    assert sum(1 for row in rows if row["period"] == "annual") >= 1
    assert sum(1 for row in rows if row["period"] == "interim") >= 1


def test_parked_source_hunter_shell_as_aex_has_fetchable_ir():
    """eng-20261103-01: SHELL.AS has live SEC FY2025 20-F and Q1 2026 quarterly 6-K bodies."""
    assert "SHELL.AS" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("SHELL.AS")
    annual = next(
        row
        for row in rows
        if row["period"] == "annual" and row["url"].endswith("shel-20251231.htm")
    )
    body = _live_fetch_filing_body(annual["url"])
    assert len(body) > 5000
    assert "form 20-f" in body.lower() or "annual report" in body.lower()
    valid, reason = _validate_ir_allowlist_body_content(annual, body, ticker="SHELL.AS")
    assert valid, reason
    interim = next(
        row for row in rows if row["period"] == "interim" and "shellq120266-k.htm" in row["url"]
    )
    interim_body = _live_fetch_filing_body(interim["url"])
    assert len(interim_body) > 5000
    valid_i, reason_i = _validate_ir_allowlist_body_content(
        interim, interim_body, ticker="SHELL.AS"
    )
    assert valid_i, reason_i


def test_parked_source_hunter_asm_as_aex_has_fetchable_ir():
    """eng-20261021-02: ASM.AS has live asm.com FY2025 annual report PDF body."""
    assert "ASM.AS" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("ASM.AS")
    annual = next(
        row
        for row in rows
        if row["period"] == "annual" and "asm-2025-annual-report.pdf" in row["url"]
    )
    body = _live_fetch_filing_body(annual["url"])
    assert len(body) > 5000
    assert "annual report" in body.lower()
    valid, reason = _validate_ir_allowlist_body_content(annual, body, ticker="ASM.AS")
    assert valid, reason


def test_fetch_filings_ir_allowlist_ftse_mib_unmeasured_builtins_eng_20260926_01(
    tmp_path: Path,
):
    """eng-20260926-01: ftse_mib buy-tier unmeasured — IR allowlist when ESEF index is empty."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    bzu = fetch_filings_ir_allowlist("BZU.MI", path=allowlist_path)
    assert len(bzu) == 3
    assert all(row["source"] == "ir_allowlist" for row in bzu)
    assert {row["period"] for row in bzu} == {"annual", "interim", "trading_update"}
    assert any("buzzi.com" in row["url"] and "Annual%20Report" in row["url"] for row in bzu)
    assert any(row["period"] == "interim" and "Half%20Year" in row["url"] for row in bzu)
    assert any(
        row["period"] == "trading_update" and "Trading%20update%20March%202026" in row["url"]
        for row in bzu
    )

    pst = fetch_filings_ir_allowlist("PST.MI", path=allowlist_path)
    assert len(pst) == 2
    assert all(row["source"] == "ir_allowlist" for row in pst)
    assert {row["period"] for row in pst} == {"annual", "interim"}
    assert any(
        "posteitaliane.it" in row["url"] and "Annual-Report-2025" in row["url"] for row in pst
    )


def test_fetch_filings_ir_allowlist_ftse_mib_inw_mi_builtins_eng_20261017_06(
    tmp_path: Path,
):
    """eng-20261017-06: INW.MI awaiting_periodic_report — inwit.it FY2025 integrated + interim PDFs."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("INW.MI", path=allowlist_path)
    assert len(rows) == 3
    assert all(row["source"] == "ir_allowlist" for row in rows)
    assert {row["period"] for row in rows} == {"annual", "interim"}
    annual = [row for row in rows if row["period"] == "annual"]
    assert len(annual) == 1
    assert "inwit-integrated-report-2025.pdf" in annual[0]["url"]
    interim = [row for row in rows if row["period"] == "interim"]
    assert len(interim) == 2
    assert any("semestrale_30_giugno_2025" in row["url"] for row in interim)
    assert any("30-settembre-2025" in row["url"] for row in interim)


def test_fetch_filings_ir_allowlist_ftse_mib_monc_mi_builtins_eng_20261017_07(
    tmp_path: Path,
):
    """eng-20261017-07: MONC.MI awaiting_periodic_report — Contentstack FY2025 + H1/Q1-2025 PDFs."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("MONC.MI", path=allowlist_path)
    assert len(rows) == 3
    assert all(row["source"] == "ir_allowlist" for row in rows)
    assert {row["period"] for row in rows} == {"annual", "interim"}
    annual = [row for row in rows if row["period"] == "annual"]
    assert len(annual) == 1
    assert "Press-Release-FY-2025" in annual[0]["url"]
    interim = [row for row in rows if row["period"] == "interim"]
    assert len(interim) == 2
    assert any("h1-2025" in row["url"] for row in interim)
    assert any("q1-2025" in row["url"] for row in interim)


def test_fetch_filings_ir_allowlist_ftse_mib_uni_mi_builtins_eng_20261017_08(
    tmp_path: Path,
):
    """eng-20261017-08: UNI.MI awaiting_periodic_report — unipol.com FY2025 + H1-2025 statutory PDFs."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("UNI.MI", path=allowlist_path)
    assert len(rows) == 2
    assert all(row["source"] == "ir_allowlist" for row in rows)
    assert {row["period"] for row in rows} == {"annual", "interim"}
    annual = [row for row in rows if row["period"] == "annual"]
    assert len(annual) == 1
    assert "unipol.com" in annual[0]["url"]
    assert "bilancio-consolidato_2025_en.pdf" in annual[0]["url"]
    interim = [row for row in rows if row["period"] == "interim"]
    assert len(interim) == 1
    assert "semestrale-consolidata-al-30-6-2025_en.pdf" in interim[0]["url"]


def test_fetch_filings_ir_allowlist_ftse_mib_ltmc_mi_builtins_eng_20261017_09(
    tmp_path: Path,
):
    """eng-20261017-09: LTMC.MI awaiting_periodic_report — lottomaticagroup.com FY2025 + H1 PDFs."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("LTMC.MI", path=allowlist_path)
    assert len(rows) == 2
    assert all(row["source"] == "ir_allowlist" for row in rows)
    assert {row["period"] for row in rows} == {"annual", "interim"}
    annual = [row for row in rows if row["period"] == "annual"]
    assert len(annual) == 1
    assert "lottomaticagroup.com" in annual[0]["url"]
    assert "Lottomatica-Annual-Report-2025-ENG.pdf" in annual[0]["url"]
    interim = [row for row in rows if row["period"] == "interim"]
    assert len(interim) == 1
    assert "Q2-2025-Results-presentation" in interim[0]["url"]


def test_fetch_filings_ir_allowlist_ftse_mib_ig_mi_builtins_eng_20261101_06(
    tmp_path: Path,
):
    """eng-20261101-06: IG.MI awaiting_periodic_report — italgas.it FY2025 integrated + H1-2025 interim PDFs."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("IG.MI", path=allowlist_path)
    assert len(rows) == 2
    assert all(row["source"] == "ir_allowlist" for row in rows)
    assert {row["period"] for row in rows} == {"annual", "interim"}
    annual = [row for row in rows if row["period"] == "annual"]
    assert len(annual) == 1
    assert "italgas.it" in annual[0]["url"]
    assert "2025-Integrated-Annual-Report.pdf" in annual[0]["url"]
    interim = [row for row in rows if row["period"] == "interim"]
    assert len(interim) == 1
    assert "Consolidated-interim-financial-statements-as-at-30-June-2025" in interim[0]["url"]


def test_fetch_filings_ir_allowlist_ftse_mib_fct_mi_builtins_eng_20261017_05(
    tmp_path: Path,
):
    """eng-20261017-05: FCT.MI awaiting_periodic_report — dam.fincantieri.com FY2025 annual PDF."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("FCT.MI", path=allowlist_path)
    assert len(rows) == 1
    assert all(row["source"] == "ir_allowlist" for row in rows)
    assert rows[0]["period"] == "annual"
    assert "dam.fincantieri.com" in rows[0]["url"]
    assert "Annual%20report%202025" in rows[0]["url"]


def test_merge_ir_allowlist_filings_bootstraps_empty_bzu_mi_index(tmp_path: Path):
    """Empty BZU.MI filings_index.json must gain IR rows for library ftse_mib measurability."""
    from value_investor.research.filings import merge_ir_allowlist_filings

    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    (filings_dir / "filings_index.json").write_text(
        json.dumps({"filings": [], "summary": {"total": 0, "with_body": 0}}),
        encoding="utf-8",
    )

    meta = merge_ir_allowlist_filings("BZU.MI", filings_dir)
    assert meta["added"] >= 1
    assert meta["total_allowlist"] >= 3

    payload = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    assert int(payload["summary"]["total"]) >= 3
    assert "ir_allowlist" in payload["sources_used"]


def test_fetch_filings_ir_allowlist_ftse_mib_ten_mi_unmeasured_eng_20261005_01(
    tmp_path: Path,
):
    """eng-20261005-01: TEN.MI unmeasured — IR allowlist when ESEF empty and SEC TEN homonym."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("TEN.MI", path=allowlist_path)
    assert len(rows) == 2
    assert all(row["source"] == "ir_allowlist" for row in rows)
    assert {row["period"] for row in rows} == {"annual", "interim"}
    assert any(row["period"] == "annual" and "ts-20251231.htm" in row["url"] for row in rows)
    assert any(row["period"] == "interim" and "f6k_050626fs.htm" in row["url"] for row in rows)
    assert "TEN.MI" in _BUILTIN_IR_URLS
    assert "TEN" not in _BUILTIN_IR_URLS


def test_merge_ir_allowlist_filings_bootstraps_empty_ten_mi_index(tmp_path: Path):
    """Empty TEN.MI filings_index.json must gain IR rows for library ftse_mib measurability."""
    from value_investor.research.filings import merge_ir_allowlist_filings

    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    (filings_dir / "filings_index.json").write_text(
        json.dumps({"filings": [], "summary": {"total": 0, "with_body": 0}}),
        encoding="utf-8",
    )

    meta = merge_ir_allowlist_filings("TEN.MI", filings_dir)
    assert meta["added"] >= 1
    assert meta["total_allowlist"] >= 2

    payload = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    assert int(payload["summary"]["total"]) >= 2
    assert "ir_allowlist" in payload["sources_used"]


def test_fetch_filings_ir_allowlist_ten_mi_live_sec_20f_eng_20261005_01():
    """eng-20261005-01: TEN.MI FY2025 SEC 20-F body passes IR allowlist validation."""
    rows = fetch_filings_ir_allowlist("TEN.MI")
    annual = next(row for row in rows if row["period"] == "annual")
    body = _live_fetch_filing_body(annual["url"])
    assert body and len(body) > 5000
    assert "tenaris" in body.lower()
    valid, reason = _validate_ir_allowlist_body_content(annual, body, ticker="TEN.MI")
    assert valid, reason


def test_fetch_filings_ir_allowlist_ten_mi_skips_sec_homonym_base_eng_20261010_02(
    tmp_path: Path,
):
    """eng-20261010-02: TEN.MI must not inherit bogus TEN base-symbol IR URLs (Tsakos homonym)."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(
        json.dumps(
            {
                "urls": {
                    "TEN": [
                        "https://www.sec.gov/Archives/edgar/data/1234567/000000000000000/wrong.htm"
                    ]
                }
            }
        ),
        encoding="utf-8",
    )
    rows = fetch_filings_ir_allowlist("TEN.MI", path=allowlist_path)
    urls = {row["url"] for row in rows}
    assert all("1190723" in url for url in urls)
    assert not any("1234567" in url for url in urls)


def test_fetch_filings_ir_allowlist_ten_mi_f6k_live_eng_20261010_02():
    """eng-20261010-02: TEN.MI Q1 2026 FS 6-K passes IR allowlist validation as interim."""
    rows = fetch_filings_ir_allowlist("TEN.MI")
    interim = next(row for row in rows if row["period"] == "interim")
    assert "f6k_050626fs.htm" in interim["url"]
    body = fetch_filing_body(interim["url"])
    assert body and len(body) > 5000
    assert "tenaris" in body.lower()
    valid, reason = _validate_ir_allowlist_body_content(interim, body, ticker="TEN.MI")
    assert valid, reason


@patch("value_investor.research.filings.fetch_filing_body")
def test_refetch_euro_filings_primary_bodies_ten_mi_eng_20261010_02(mock_fetch, tmp_path: Path):
    """eng-20261010-02: euro primary pipeline bootstraps empty TEN.MI index from IR allowlist."""
    from value_investor.research.filings import refetch_euro_filings_primary_bodies

    mock_fetch.return_value = (
        "Tenaris S.A. consolidated financial statements revenue operating income "
        "pipe seamless tubular products interim quarter " * 40
    )
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    (filings_dir / "filings_index.json").write_text(
        json.dumps({"filings": [], "summary": {"with_body": 0, "total": 0}}),
        encoding="utf-8",
    )
    result = refetch_euro_filings_primary_bodies(
        filings_dir,
        ticker="TEN.MI",
        company_name="Tenaris S.A.",
        max_bodies=5,
    )
    assert result["with_body_after"] >= 1
    assert result["fetched"] >= 1
    assert result["ir_allowlist"].get("allowlist_count", 0) >= 2
    payload = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    assert int(payload["summary"]["total"]) >= 2
    assert int(payload["summary"]["interim"]) >= 1
    assert any(row.get("has_body") for row in payload.get("filings") or [])


def test_fetch_filings_ir_allowlist_bzu_mi_trading_update_live_eng_20261003_01():
    """eng-20261003-01: BZU.MI third IR PDF clears library thin_body (≥3 bodied filings)."""
    rows = fetch_filings_ir_allowlist("BZU.MI")
    trading = next(
        row
        for row in rows
        if row["period"] == "trading_update" and "Trading%20update%20March%202026" in row["url"]
    )
    body = fetch_filing_body(trading["url"])
    assert body and len(body) > 5000
    valid, reason = _validate_ir_allowlist_body_content(trading, body, ticker="BZU.MI")
    assert valid, reason


def test_fetch_filings_ir_allowlist_dax_unmeasured_builtins_eng_20260922_05(tmp_path: Path):
    """eng-20260922-05: dax buy-tier unmeasured — IR allowlist when ESEF index is empty."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    for ticker in ("HEI.DE", "DTG.DE", "FRE.DE", "HNR1.DE", "HEN3.DE"):
        rows = fetch_filings_ir_allowlist(ticker, path=allowlist_path)
        assert rows, ticker
        assert all(row["source"] == "ir_allowlist" for row in rows)
        assert any(row["period"] == "annual" for row in rows)

    vow3 = fetch_filings_ir_allowlist("VOW3.DE", path=allowlist_path)
    assert len(vow3) == 2
    assert all(row["source"] == "ir_allowlist" for row in vow3)
    assert any("volkswagen-group.com" in row["url"] for row in vow3)
    assert sum(1 for row in vow3 if row["period"] == "interim") >= 1


def test_merge_ir_allowlist_filings_bootstraps_empty_hei_de_index(tmp_path: Path):
    """Empty HEI.DE filings_index.json must gain IR rows for library dax measurability."""
    from value_investor.research.filings import merge_ir_allowlist_filings

    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    (filings_dir / "filings_index.json").write_text(
        json.dumps({"filings": [], "summary": {"total": 0, "with_body": 0}}),
        encoding="utf-8",
    )

    meta = merge_ir_allowlist_filings("HEI.DE", filings_dir)
    assert meta["added"] >= 1
    assert meta["total_allowlist"] >= 3

    payload = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    assert int(payload["summary"]["total"]) >= 3
    assert "ir_allowlist" in payload["sources_used"]


def test_fetch_filings_ir_allowlist_hei_de_unmeasured_eng_20261006_01(tmp_path: Path):
    """eng-20261006-01: HEI.DE unmeasured — IR allowlist when ESEF index is empty."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("HEI.DE", path=allowlist_path)
    assert len(rows) >= 3
    assert all(row["source"] == "ir_allowlist" for row in rows)
    assert any(row["period"] == "annual" for row in rows)
    assert any(row["period"] == "interim" for row in rows)
    assert any("heidelbergmaterials.com" in row["url"] for row in rows)
    assert "HEI.DE" in _BUILTIN_IR_URLS


def test_fetch_filings_ir_allowlist_hei_de_h1_live_eng_20261006_01():
    """eng-20261006-01: HEI.DE H1 2025 statutory PDF passes IR allowlist validation."""
    rows = fetch_filings_ir_allowlist("HEI.DE")
    interim = next(
        row
        for row in rows
        if row["period"] == "interim" and "Half-year_financial_report_2025" in row["url"]
    )
    body = fetch_filing_body(interim["url"])
    assert body and len(body) > 5000
    assert "heidelberg" in body.lower()
    valid, reason = _validate_ir_allowlist_body_content(interim, body, ticker="HEI.DE")
    assert valid, reason


@patch("value_investor.research.filings._fetch_ir_allowlist_body")
def test_refetch_euro_filings_primary_bodies_hei_de_eng_20261006_01(mock_fetch, tmp_path: Path):
    """eng-20261006-01: euro primary pipeline bootstraps empty HEI.DE index from IR allowlist."""
    from value_investor.research.filings import refetch_euro_filings_primary_bodies

    mock_fetch.return_value = (
        (
            "Heidelberg Materials consolidated financial statements revenue operating margin "
            "half year interim report " * 40
        ),
        "pdf",
    )
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    (filings_dir / "filings_index.json").write_text(
        json.dumps({"filings": [], "summary": {"with_body": 0, "total": 0}}),
        encoding="utf-8",
    )
    result = refetch_euro_filings_primary_bodies(
        filings_dir,
        ticker="HEI.DE",
        company_name="Heidelberg Materials AG",
        max_bodies=5,
    )
    assert result["with_body_after"] >= 1
    assert result["fetched"] >= 1
    assert result["ir_allowlist"].get("allowlist_count", 0) >= 3
    payload = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    assert int(payload["summary"]["total"]) >= 3
    assert any(row.get("has_body") for row in payload.get("filings") or [])


def test_filing_source_surface_hei_de_ir_allowlist_direct_eng_20261026_02():
    """eng-20261026-02: parked HEI.DE must gain ir_allowlist_direct surface for exhaustion release."""
    from value_investor.research.filings import filing_source_surface, ir_allowlist_direct_eligible

    assert ir_allowlist_direct_eligible("HEI.DE")
    assert filing_source_surface("dax", "HEI.DE") == "euro_filings+ir_allowlist_direct"


def test_load_exhaustion_releases_parked_hei_de_ir_surface_eng_20261026_02(tmp_path: Path):
    """eng-20261026-02: dax HEI.DE parked at euro_filings is released when IR allowlist surface ships."""
    from value_investor.library_ingest_exhaustion import load_ingest_exhaustion
    from value_investor.storage import write_json

    write_json(
        tmp_path / "markets" / "dax" / "ingest_exhaustion.json",
        {
            "market_id": "dax",
            "exhausted": True,
            "parked": [
                {
                    "ticker": "HEI.DE",
                    "reason": "unfetchable_iwb",
                    "source_surface": "euro_filings",
                },
                {
                    "ticker": "NOTICKER.DE",
                    "reason": "unfetchable_iwb",
                    "source_surface": "euro_filings",
                },
            ],
        },
        compact=False,
    )
    payload = load_ingest_exhaustion("dax", library_root=tmp_path)
    assert "HEI.DE" in payload["surface_released"]
    assert [row["ticker"] for row in payload["parked"]] == ["NOTICKER.DE"]


@patch("value_investor.research.filings._fetch_ir_allowlist_body")
def test_refetch_ir_allowlist_hei_de_h1_interim_eng_20261026_02(mock_fetch, tmp_path: Path):
    """eng-20261026-02: leftover H1 row must refetch so library ingest clears indexed_without_body."""
    mock_fetch.return_value = (
        "Heidelberg Materials half year interim financial report consolidated revenue "
        "operating profit cash flow " * 40,
        "pdf",
    )
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    (filings_dir / "filings_index.json").write_text(
        json.dumps(
            {
                "filings": [
                    {
                        "id": "ir_ad5fd414650fb689",
                        "source": "ir_allowlist",
                        "url": "https://www.heidelbergmaterials.com/system/files/2025-07/Heidelberg_Materials_Half-year_financial_report_2025.pdf",
                        "period": "interim",
                        "has_body": False,
                    },
                    {
                        "id": "ir_b0e06b2966d9ae0d",
                        "source": "ir_allowlist",
                        "url": "https://www.heidelbergmaterials.com/system/files/2026-03/HM_Annual_Financial_Statements_2025.pdf",
                        "period": "annual",
                        "has_body": True,
                        "body_path": str(filings_dir / "bodies" / "ir_b0e06b2966d9ae0d.txt"),
                    },
                ],
                "summary": {"with_body": 1, "total": 2},
            }
        ),
        encoding="utf-8",
    )
    (filings_dir / "bodies").mkdir()
    (filings_dir / "bodies" / "ir_b0e06b2966d9ae0d.txt").write_text(
        "annual " * 500, encoding="utf-8"
    )

    result = refetch_ir_allowlist_filing_bodies(
        filings_dir,
        ticker="HEI.DE",
        company_name="Heidelberg Materials AG",
        max_bodies=3,
    )
    assert result["attempted"] >= 1
    assert result["fetched"] >= 1
    payload = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    interim = next(row for row in payload["filings"] if row["period"] == "interim")
    assert interim.get("has_body") is True


def test_parked_source_hunter_hei_de_dax_has_fetchable_ir_eng_20261026_02():
    """eng-20261026-02: HEI.DE H1 2025 statutory PDF fetches and passes IR validation."""
    assert "HEI.DE" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("HEI.DE")
    interim = next(row for row in rows if row["period"] == "interim")
    assert "Half-year_financial_report_2025" in interim["url"]
    body = _live_fetch_filing_body(interim["url"])
    assert body and len(body) > 5000
    valid, reason = _validate_ir_allowlist_body_content(interim, body, ticker="HEI.DE")
    assert valid, reason


def test_fetch_filings_ir_allowlist_hang_seng_unmeasured_builtins_eng_20260930_03(
    tmp_path: Path,
):
    """eng-20260930-03: hang_seng buy-tier unmeasured — HKEX/IR PDF seeds when Google News empty."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    sinopharm = fetch_filings_ir_allowlist("1099.HK", path=allowlist_path)
    assert len(sinopharm) == 2
    assert all(row["source"] == "ir_allowlist" for row in sinopharm)
    assert all(row["period"] == "annual" for row in sinopharm)
    assert any("hkexnews.hk" in row["url"] for row in sinopharm)

    for ticker in ("1378.HK", "0762.HK", "2382.HK", "6862.HK"):
        rows = fetch_filings_ir_allowlist(ticker, path=allowlist_path)
        assert rows, ticker
        assert all(row["source"] == "ir_allowlist" for row in rows)
        assert any(row["period"] == "annual" for row in rows)


def test_fetch_filings_ir_allowlist_hang_seng_zero_body_builtins_eng_20260930_03(
    tmp_path: Path,
):
    """eng-20260930-03: hang_seng zero-body — statutory PDFs alongside indexed news shells."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    for ticker in ("0288.HK", "0857.HK", "0868.HK", "1113.HK", "0285.HK"):
        rows = fetch_filings_ir_allowlist(ticker, path=allowlist_path)
        assert rows, ticker
        assert all(row["source"] == "ir_allowlist" for row in rows)
        assert any(row["period"] == "annual" for row in rows)


def test_fetch_filings_ir_allowlist_sti_unmeasured_builtins_eng_20261002_14(tmp_path: Path):
    """eng-20261002-14: sti buy-tier unmeasured BUOU.SI — SGX statutory PDF seeds."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("BUOU.SI", path=allowlist_path)
    assert len(rows) >= 2
    assert all(row["source"] == "ir_allowlist" for row in rows)
    assert any(row["period"] == "annual" for row in rows)
    assert any("links.sgx.com" in row["url"] for row in rows)


def test_merge_ir_allowlist_filings_bootstraps_empty_buou_si_index(tmp_path: Path):
    """Empty BUOU.SI filings_index.json must gain IR rows for library sti measurability."""
    from value_investor.research.filings import merge_ir_allowlist_filings

    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    (filings_dir / "filings_index.json").write_text(
        json.dumps({"filings": [], "summary": {"total": 0, "with_body": 0}}),
        encoding="utf-8",
    )

    meta = merge_ir_allowlist_filings("BUOU.SI", filings_dir)
    assert meta["added"] >= 1
    assert meta["total_allowlist"] >= 2

    payload = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    assert int(payload["summary"]["total"]) >= 2
    assert "ir_allowlist" in payload["sources_used"]


def test_fetch_filings_ir_allowlist_sti_j36_si_builtins_eng_20261012_01(tmp_path: Path):
    """eng-20261012-01: sti parked J36.SI — SGX annual/interim/preliminary statutory PDF seeds."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("J36.SI", path=allowlist_path)
    assert len(rows) == 3
    assert all(row["source"] == "ir_allowlist" for row in rows)
    assert any(row["period"] == "annual" for row in rows)
    assert any(row["period"] == "interim" for row in rows)
    urls = [row["url"] for row in rows]
    assert any("Annual%20Report%202024.pdf" in url for url in urls)
    assert any("853959_JMH.pdf" in url for url in urls)
    assert any("877984_JMH.pdf" in url for url in urls)
    assert all("links.sgx.com" in url for url in urls)


def test_merge_ir_allowlist_filings_bootstraps_empty_j36_si_index(tmp_path: Path):
    """Empty J36.SI filings_index.json must gain IR rows for library sti measurability."""
    from value_investor.research.filings import merge_ir_allowlist_filings

    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    (filings_dir / "filings_index.json").write_text(
        json.dumps({"filings": [], "summary": {"total": 0, "with_body": 0}}),
        encoding="utf-8",
    )

    meta = merge_ir_allowlist_filings("J36.SI", filings_dir)
    assert meta["added"] >= 1
    assert meta["total_allowlist"] == 3

    payload = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    assert int(payload["summary"]["total"]) == 3
    assert "ir_allowlist" in payload["sources_used"]


def test_parked_source_hunter_j36_si_sti_has_fetchable_ir():
    """eng-20261012-01: J36.SI has live-fetchable SGX statutory PDF filings."""
    assert "J36.SI" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("J36.SI")
    assert len(rows) == 3
    urls = [row["url"] for row in rows]
    assert all("links.sgx.com" in url for url in urls)
    annual_url = next(
        url for url in urls if "Annual%20Report%202024.pdf" in url or "877984_JMH.pdf" in url
    )
    body = _live_fetch_filing_body(annual_url)
    assert len(body) >= 50000


def test_fetch_filings_ir_allowlist_sti_bs6_si_builtins_eng_20261013_01(tmp_path: Path):
    """eng-20261013-01: sti parked BS6.SI — SGX annual/interim statutory PDF seeds."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("BS6.SI", path=allowlist_path)
    assert len(rows) == 3
    assert all(row["source"] == "ir_allowlist" for row in rows)
    assert sum(1 for row in rows if row["period"] == "annual") == 2
    assert sum(1 for row in rows if row["period"] == "interim") == 1
    urls = [row["url"] for row in rows]
    assert any("Annual%20Report%20FY2024.pdf" in url for url in urls)
    assert any("Annual%20Report%20FY2025.pdf" in url for url in urls)
    assert any("1H2025_results" in url for url in urls)
    assert all("links.sgx.com" in url for url in urls)


def test_merge_ir_allowlist_filings_bootstraps_empty_bs6_si_index(tmp_path: Path):
    """Empty BS6.SI filings_index.json must gain IR rows for library sti measurability."""
    from value_investor.research.filings import merge_ir_allowlist_filings

    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    (filings_dir / "filings_index.json").write_text(
        json.dumps({"filings": [], "summary": {"total": 0, "with_body": 0}}),
        encoding="utf-8",
    )

    meta = merge_ir_allowlist_filings("BS6.SI", filings_dir)
    assert meta["added"] >= 1
    assert meta["total_allowlist"] == 3

    payload = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    assert int(payload["summary"]["total"]) == 3
    assert "ir_allowlist" in payload["sources_used"]


@patch(
    "value_investor.research.source_host_health.skip_reason",
    side_effect=lambda url, **kw: "blocked host" if "links.sgx.com" in str(url) else None,
)
def test_parked_source_hunter_bs6_si_sti_has_fetchable_ir(_mock_skip):
    """eng-20261013-01: BS6.SI issuer mirror PDF fetchable when links.sgx.com is blocked."""
    assert "BS6.SI" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("BS6.SI")
    assert len(rows) == 3
    urls = [row["url"] for row in rows]
    assert all("links.sgx.com" in url for url in urls)
    annual_row = next(row for row in rows if "Annual%20Report%20FY2025.pdf" in row["url"])
    fetch_url = _resolve_ir_allowlist_fetch_url(annual_row["url"])
    assert "yzjship.com" in fetch_url
    body, _fmt = _fetch_ir_allowlist_body(
        annual_row, ticker="BS6.SI", company_name="Yangzijiang Shipbuilding Holdings Ltd"
    )
    assert len(body) >= 50000


def test_fetch_filings_ir_allowlist_sti_y92_si_builtins_eng_20261013_09(tmp_path: Path):
    """eng-20261013-09: sti buy-tier leftover Y92.SI — SGX annual/interim statutory PDF seeds."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("Y92.SI", path=allowlist_path)
    assert len(rows) == 3
    assert all(row["source"] == "ir_allowlist" for row in rows)
    assert sum(1 for row in rows if row["period"] == "annual") == 2
    assert sum(1 for row in rows if row["period"] == "interim") == 1
    urls = [row["url"] for row in rows]
    assert any("THBEV_Annual_Report_2025_EN.pdf" in url for url in urls)
    assert any("THBEV_Annual_Report_2024_EN.pdf" in url for url in urls)
    assert any("1HFY2025_SGX" in url for url in urls)
    assert all("links.sgx.com" in url for url in urls)


def test_merge_ir_allowlist_filings_bootstraps_empty_y92_si_index(tmp_path: Path):
    """Empty Y92.SI filings_index.json must gain IR rows for library sti measurability."""
    from value_investor.research.filings import merge_ir_allowlist_filings

    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    (filings_dir / "filings_index.json").write_text(
        json.dumps({"filings": [], "summary": {"total": 0, "with_body": 0}}),
        encoding="utf-8",
    )

    meta = merge_ir_allowlist_filings("Y92.SI", filings_dir)
    assert meta["added"] >= 1
    assert meta["total_allowlist"] == 3

    payload = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    assert int(payload["summary"]["total"]) == 3
    assert "ir_allowlist" in payload["sources_used"]


@patch(
    "value_investor.research.source_host_health.skip_reason",
    side_effect=lambda url, **kw: "blocked host" if "links.sgx.com" in str(url) else None,
)
def test_parked_source_hunter_y92_si_sti_has_fetchable_ir(_mock_skip):
    """eng-20261013-09: Y92.SI thaibev investor mirror fetchable when links.sgx.com blocked."""
    assert "Y92.SI" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("Y92.SI")
    assert len(rows) == 3
    urls = [row["url"] for row in rows]
    assert all("links.sgx.com" in url for url in urls)
    annual_row = next(row for row in rows if "THBEV_Annual_Report_2025_EN.pdf" in row["url"])
    fetch_url = _resolve_ir_allowlist_fetch_url(annual_row["url"])
    assert "thaibev.com" in fetch_url
    body, _fmt = _fetch_ir_allowlist_body(
        annual_row, ticker="Y92.SI", company_name="Thai Beverage Public Company Limited"
    )
    assert body and len(body) >= 30000


def test_ir_allowlist_period_classifies_y92_si_1hfy25_slug():
    """eng-20261013-09: 1HFY2025 SGX slug must map to interim (not annual fy token)."""
    assert (
        _ir_allowlist_period_from_url(
            "https://links.sgx.com/FileOpen/1HFY2025_SGX%20Format.ashx?App=Announcement&FileID=845031"
        )
        == "interim"
    )


def test_fetch_filings_ir_allowlist_sti_n2iu_si_builtins_eng_20261016_02(tmp_path: Path):
    """eng-20261016-02: sti parked N2IU.SI — SGX annual/interim statutory PDF seeds."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("N2IU.SI", path=allowlist_path)
    assert len(rows) == 3
    assert all(row["source"] == "ir_allowlist" for row in rows)
    assert sum(1 for row in rows if row["period"] == "annual") == 1
    assert sum(1 for row in rows if row["period"] == "interim") == 2
    urls = [row["url"] for row in rows]
    assert any("Annual%20Report%202024_25.pdf" in url for url in urls)
    assert any("2QFY2526%20SGXNet.pdf" in url for url in urls)
    assert any("2QFY2425%20SGXNet.pdf" in url for url in urls)
    assert all("links.sgx.com" in url for url in urls)


def test_merge_ir_allowlist_filings_bootstraps_empty_n2iu_si_index(tmp_path: Path):
    """Empty N2IU.SI filings_index.json must gain IR rows for library sti measurability."""
    from value_investor.research.filings import merge_ir_allowlist_filings

    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    (filings_dir / "filings_index.json").write_text(
        json.dumps({"filings": [], "summary": {"total": 0, "with_body": 0}}),
        encoding="utf-8",
    )

    meta = merge_ir_allowlist_filings("N2IU.SI", filings_dir)
    assert meta["added"] >= 1
    assert meta["total_allowlist"] == 3

    payload = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    assert int(payload["summary"]["total"]) == 3
    assert "ir_allowlist" in payload["sources_used"]


def test_parked_source_hunter_n2iu_si_sti_has_fetchable_ir():
    """eng-20261016-02: N2IU.SI (MPACT) has live-fetchable SGX statutory PDF filings."""
    assert "N2IU.SI" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("N2IU.SI")
    assert len(rows) == 3
    urls = [row["url"] for row in rows]
    assert all("links.sgx.com" in url for url in urls)
    annual_url = next(url for url in urls if "Annual%20Report%202024_25.pdf" in url)
    body = _live_fetch_filing_body(annual_url)
    assert len(body) >= 50000


def test_fetch_filings_ir_allowlist_sti_me8u_si_builtins_eng_20261023_01(tmp_path: Path):
    """eng-20261023-01: sti parked ME8U.SI — SGX annual/interim statutory PDF seeds."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("ME8U.SI", path=allowlist_path)
    assert len(rows) == 3
    assert all(row["source"] == "ir_allowlist" for row in rows)
    assert sum(1 for row in rows if row["period"] == "annual") == 1
    assert sum(1 for row in rows if row["period"] == "interim") == 2
    urls = [row["url"] for row in rows]
    assert any("MIT_AR2024_2025" in url for url in urls)
    assert any("1QFY25%20Results" in url for url in urls)
    assert any("2QFY24%20Results" in url for url in urls)
    assert all("links.sgx.com" in url for url in urls)


def test_merge_ir_allowlist_filings_bootstraps_empty_me8u_si_index(tmp_path: Path):
    """Empty ME8U.SI filings_index.json must gain IR rows for library sti measurability."""
    from value_investor.research.filings import merge_ir_allowlist_filings

    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    (filings_dir / "filings_index.json").write_text(
        json.dumps({"filings": [], "summary": {"total": 0, "with_body": 0}}),
        encoding="utf-8",
    )

    meta = merge_ir_allowlist_filings("ME8U.SI", filings_dir)
    assert meta["added"] >= 1
    assert meta["total_allowlist"] == 3

    payload = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    assert int(payload["summary"]["total"]) == 3
    assert "ir_allowlist" in payload["sources_used"]


def test_parked_source_hunter_me8u_si_sti_has_fetchable_ir():
    """eng-20261023-01: ME8U.SI (Mapletree Industrial Trust) has live-fetchable SGX statutory PDFs."""
    assert "ME8U.SI" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("ME8U.SI")
    assert len(rows) == 3
    urls = [row["url"] for row in rows]
    assert all("links.sgx.com" in url for url in urls)
    annual_url = next(url for url in urls if "MIT_AR2024_2025" in url)
    body = _live_fetch_filing_body(annual_url)
    assert len(body) >= 50000


def test_ir_allowlist_period_classifies_me8u_si_qfy_fileopen_slugs():
    """eng-20261023-01: *QFY* MIT FileOpen slugs must map to interim (not annual fy token)."""
    assert (
        _ir_allowlist_period_from_url(
            "https://links.sgx.com/FileOpen/20250728_1QFY25%20Results_Financial%20Statement.ashx?App=Announcement&FileID=853321"
        )
        == "interim"
    )
    assert (
        _ir_allowlist_period_from_url(
            "https://links.sgx.com/FileOpen/20241029_2QFY24%20Results_Financial%20Statement.ashx?App=Announcement&FileID=823421"
        )
        == "interim"
    )


def test_fetch_filings_ir_allowlist_sti_u14_si_builtins_eng_20261028_05(tmp_path: Path):
    """eng-20261028-05: sti parked U14.SI — SGX annual/interim statutory PDF seeds."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("U14.SI", path=allowlist_path)
    assert len(rows) == 3
    assert all(row["source"] == "ir_allowlist" for row in rows)
    assert sum(1 for row in rows if row["period"] == "annual") == 2
    assert sum(1 for row in rows if row["period"] == "interim") == 1
    urls = [row["url"] for row in rows]
    assert any("Annual%20Report%202025.pdf" in url for url in urls)
    assert any("Annual%20Report%202024.pdf" in url for url in urls)
    assert any("1H2025_Final.pdf" in url for url in urls)
    assert all("links.sgx.com" in url for url in urls)


def test_merge_ir_allowlist_filings_bootstraps_empty_u14_si_index(tmp_path: Path):
    """Empty U14.SI filings_index.json must gain IR rows for library sti measurability."""
    from value_investor.research.filings import merge_ir_allowlist_filings

    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    (filings_dir / "filings_index.json").write_text(
        json.dumps({"filings": [], "summary": {"total": 0, "with_body": 0}}),
        encoding="utf-8",
    )

    meta = merge_ir_allowlist_filings("U14.SI", filings_dir)
    assert meta["added"] >= 1
    assert meta["total_allowlist"] == 3

    payload = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    assert int(payload["summary"]["total"]) == 3
    assert "ir_allowlist" in payload["sources_used"]


@patch(
    "value_investor.research.source_host_health.skip_reason",
    side_effect=lambda url, **kw: "blocked host" if "links.sgx.com" in str(url) else None,
)
def test_parked_source_hunter_u14_si_sti_has_fetchable_ir(_mock_skip):
    """eng-20261028-05: U14.SI uol.com.sg mirror fetchable when links.sgx.com blocked."""
    assert "U14.SI" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("U14.SI")
    assert len(rows) == 3
    urls = [row["url"] for row in rows]
    assert all("links.sgx.com" in url for url in urls)
    annual_row = next(row for row in rows if "Annual%20Report%202025.pdf" in row["url"])
    fetch_url = _resolve_ir_allowlist_fetch_url(annual_row["url"])
    assert "uol.com.sg" in fetch_url
    body, _fmt = _fetch_ir_allowlist_body(
        annual_row, ticker="U14.SI", company_name="UOL Group Limited"
    )
    assert len(body) >= 50000


def test_ir_allowlist_period_classifies_u14_si_1h2025_final_slug():
    """eng-20261028-05: 1H2025_Final SGX slug must map to interim (not other)."""
    assert (
        _ir_allowlist_period_from_url(
            "https://links.sgx.com/1.0.0/corporate-announcements/U776Y0C8YROX8M8K/855378_1.%20UOL%201H2025_Final.pdf"
        )
        == "interim"
    )


def test_filing_source_surface_u14_si_ir_allowlist_direct_eng_20261102_02():
    """eng-20261102-02: sti U14.SI parked at asia_filings must gain ir_allowlist_direct surface."""
    from value_investor.research.filings import filing_source_surface, ir_allowlist_direct_eligible

    assert ir_allowlist_direct_eligible("U14.SI")
    assert filing_source_surface("sti", "U14.SI") == "asia_filings+ir_allowlist_direct"


def test_load_exhaustion_releases_parked_u14_si_ir_surface_eng_20261102_02(tmp_path: Path):
    """eng-20261102-02: sti U14.SI unparks when IR allowlist direct surface ships."""
    from value_investor.library_ingest_exhaustion import load_ingest_exhaustion
    from value_investor.storage import write_json

    write_json(
        tmp_path / "markets" / "sti" / "ingest_exhaustion.json",
        {
            "market_id": "sti",
            "exhausted": True,
            "parked": [
                {
                    "ticker": "U14.SI",
                    "reason": "unfetchable_iwb",
                    "source_surface": "asia_filings",
                },
                {
                    "ticker": "D05.SI",
                    "reason": "unfetchable_iwb",
                    "source_surface": "asia_filings",
                },
            ],
        },
        compact=False,
    )
    payload = load_ingest_exhaustion("sti", library_root=tmp_path)
    assert "U14.SI" in payload["surface_released"]
    assert [row["ticker"] for row in payload["parked"]] == ["D05.SI"]
    assert payload["exhausted"] is False


@patch("value_investor.research.filings._fetch_ir_allowlist_body")
def test_refetch_ir_allowlist_u14_si_statutory_eng_20261102_02(mock_fetch, tmp_path: Path):
    """eng-20261102-02: U14.SI SGX allowlist rows must refetch for gap-closure stats."""
    mock_fetch.return_value = (
        "UOL Group Limited consolidated revenue profit cash flow annual report " * 40,
        "pdf",
    )
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    (filings_dir / "filings_index.json").write_text(
        json.dumps(
            {
                "filings": [
                    {
                        "id": "ir_cdb04db911a0eed6",
                        "source": "ir_allowlist",
                        "url": "https://links.sgx.com/1.0.0/corporate-announcements/IJ2GH7ZTV024QR4R/881833_UOL%20Group%20Limited%20-%20Annual%20Report%202025.pdf",
                        "period": "annual",
                        "has_body": False,
                    }
                ],
                "summary": {"with_body": 0, "total": 1},
            }
        ),
        encoding="utf-8",
    )

    result = refetch_ir_allowlist_filing_bodies(
        filings_dir,
        ticker="U14.SI",
        company_name="UOL Group Limited",
        max_bodies=3,
    )
    assert result["attempted"] >= 1
    assert result["fetched"] >= 1
    payload = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    assert payload["filings"][0].get("has_body") is True


def test_fetch_filings_ir_allowlist_sti_c6l_si_builtins_eng_20261114_02(tmp_path: Path):
    """eng-20261114-02: sti buy-tier C6L.SI — SGX annual/interim statutory PDF seeds."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("C6L.SI", path=allowlist_path)
    assert len(rows) == 3
    assert all(row["source"] == "ir_allowlist" for row in rows)
    assert sum(1 for row in rows if row["period"] == "annual") == 1
    assert sum(1 for row in rows if row["period"] == "interim") == 2
    urls = [row["url"] for row in rows]
    assert any("FS-fy2526" in url for url in urls)
    assert any("nr-q2fy2627" in url for url in urls)
    assert any("slide-q2fy2526" in url for url in urls)
    assert all("links.sgx.com" in url for url in urls)


def test_merge_ir_allowlist_filings_bootstraps_empty_c6l_si_index(tmp_path: Path):
    """Empty C6L.SI filings_index.json must gain IR rows for library sti measurability."""
    from value_investor.research.filings import merge_ir_allowlist_filings

    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    (filings_dir / "filings_index.json").write_text(
        json.dumps({"filings": [], "summary": {"total": 0, "with_body": 0}}),
        encoding="utf-8",
    )

    meta = merge_ir_allowlist_filings("C6L.SI", filings_dir)
    assert meta["added"] >= 1
    assert meta["total_allowlist"] == 3

    payload = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    assert int(payload["summary"]["total"]) == 3
    assert "ir_allowlist" in payload["sources_used"]


@patch(
    "value_investor.research.source_host_health.skip_reason",
    side_effect=lambda url, **kw: "blocked host" if "links.sgx.com" in str(url) else None,
)
def test_parked_source_hunter_c6l_si_sti_has_fetchable_ir(_mock_skip):
    """eng-20261114-02: C6L.SI singaporeair mirror fetchable when links.sgx.com blocked."""
    assert "C6L.SI" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("C6L.SI")
    assert len(rows) == 3
    urls = [row["url"] for row in rows]
    assert all("links.sgx.com" in url for url in urls)
    annual_row = next(row for row in rows if "FS-fy2526" in row["url"])
    fetch_url = _resolve_ir_allowlist_fetch_url(annual_row["url"])
    assert "singaporeair.com" in fetch_url
    body, _fmt = _fetch_ir_allowlist_body(
        annual_row, ticker="C6L.SI", company_name="Singapore Airlines Limited"
    )
    assert len(body) >= 50000
    assert "singapore airlines" in body.lower()


def test_ir_allowlist_period_classifies_c6l_si_fs_and_q2fy_slugs():
    """eng-20261114-02: C6L.SI SGX FileOpen slugs must map annual/interim (not fy false-positive)."""
    assert (
        _ir_allowlist_period_from_url(
            "https://links.sgx.com/FileOpen/FS-fy2526.ashx?App=Announcement&FileID=888804"
        )
        == "annual"
    )
    # eng-20261116-01: FS-fy2526 override keeps annual even if fy heuristics change.
    assert (
        _IR_ALLOWLIST_URL_PERIOD[
            "https://links.sgx.com/FileOpen/FS-fy2526.ashx?App=Announcement&FileID=888804"
        ]
        == "annual"
    )
    assert (
        _ir_allowlist_period_from_url(
            "https://links.sgx.com/FileOpen/nr-q2fy2627.ashx?App=Announcement&FileID=911002"
        )
        == "interim"
    )
    assert (
        _ir_allowlist_period_from_url(
            "https://links.sgx.com/FileOpen/slide-q2fy2526.ashx?App=Announcement&FileID=867072"
        )
        == "interim"
    )


def test_filing_source_surface_c6l_si_ir_allowlist_direct_eng_20261114_02():
    """eng-20261114-02: sti C6L.SI no_key_bodies must gain ir_allowlist_direct surface."""
    from value_investor.research.filings import filing_source_surface, ir_allowlist_direct_eligible

    assert ir_allowlist_direct_eligible("C6L.SI")
    assert filing_source_surface("sti", "C6L.SI") == "asia_filings+ir_allowlist_direct"


@patch("value_investor.research.filings.refetch_ir_presentation_sources")
def test_ensure_ir_allowlist_direct_merges_before_refetch_c6l_si(
    mock_refetch,
    tmp_path: Path,
):
    """eng-20261116-01: sti C6L.SI zero_body must merge SGX allowlist then attempt IR refetch."""
    from value_investor.research.filings import (
        ensure_ir_allowlist_direct_filings_ingested,
        filings_index_ir_allowlist_direct_gap,
    )

    sources_dir = tmp_path / "sources"
    filings_dir = sources_dir / "filings"
    filings_dir.mkdir(parents=True)
    (filings_dir / "filings_index.json").write_text(
        json.dumps(
            {
                "summary": {"total": 1, "with_body": 0, "annual": 0, "interim": 0},
                "filings": [
                    {
                        "id": "gn1",
                        "source": "google_news_asia",
                        "url": "https://news.google.com/foo",
                        "period": "other",
                        "has_body": False,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    assert filings_index_ir_allowlist_direct_gap(
        json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    )

    mock_refetch.return_value = {
        "attempted": 3,
        "fetched": 3,
        "with_body_after": 3,
        "allowlist_count": 3,
    }

    result = ensure_ir_allowlist_direct_filings_ingested(
        sources_dir,
        ticker="C6L.SI",
        company_name="Singapore Airlines Limited",
        market="sti",
        deepen_history=True,
    )

    assert result["skipped"] is False
    assert int(result["merge"]["total_allowlist"]) == 3
    assert int(result["merge"]["added"]) >= 1
    assert result["attempted"] == 3
    mock_refetch.assert_called_once()
    payload = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    assert int(payload["summary"]["total"]) >= 3
    assert "ir_allowlist" in payload["sources_used"]


def test_refetch_ir_allowlist_retries_c6l_si_sgx_unfetchable_eng_20261116_02(
    tmp_path: Path, monkeypatch
):
    """eng-20261116-02: sti C6L.SI SGX FileOpen rows retry after ir_allowlist_fetch_failed (not 0/0)."""
    from value_investor.research.filings import _BUILTIN_IR_URLS, refetch_ir_allowlist_filing_bodies

    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    filings: list[dict] = []
    for url in _BUILTIN_IR_URLS["C6L.SI"]:
        digest = __import__("hashlib").sha256(url.encode("utf-8")).hexdigest()[:16]
        period = "annual" if "FS-fy2526" in url else "interim"
        filings.append(
            {
                "id": f"ir_{digest}",
                "source": "ir_allowlist",
                "headline": f"IR allowlist document — {url.rsplit('/', 1)[-1]}",
                "url": url,
                "period": period,
                "has_body": False,
                "unfetchable": True,
                "unfetchable_reason": "ir_allowlist_fetch_failed",
            }
        )
    (filings_dir / "filings_index.json").write_text(
        json.dumps({"filings": filings, "summary": {"with_body": 0, "total": len(filings)}}),
        encoding="utf-8",
    )

    def fake_fetch(_row, *, ticker, company_name="", investegate_cache=None):
        return (
            "Singapore Airlines Limited consolidated revenue profit passenger load factor " * 25,
            "pdf",
        )

    monkeypatch.setattr(
        "value_investor.research.filings._fetch_ir_allowlist_body",
        fake_fetch,
    )
    result = refetch_ir_allowlist_filing_bodies(
        filings_dir,
        "C6L.SI",
        company_name="Singapore Airlines Limited",
        max_bodies=5,
    )
    assert int(result.get("retry_cleared") or 0) == 3
    assert result["attempted"] == 3
    assert int(result.get("skipped_unfetchable") or 0) == 0
    assert result["fetched"] >= 1
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    assert int(saved["summary"]["with_body"]) >= 1
    assert all(row.get("unfetchable") is not True for row in saved["filings"])


def test_fetch_filings_ir_allowlist_sti_g13_si_builtins_eng_20261115_03(tmp_path: Path):
    """eng-20261115-03: sti buy-tier leftover G13.SI — SGX annual/interim statutory PDF seeds."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("G13.SI", path=allowlist_path)
    assert len(rows) == 3
    assert all(row["source"] == "ir_allowlist" for row in rows)
    assert sum(1 for row in rows if row["period"] == "annual") == 2
    assert sum(1 for row in rows if row["period"] == "interim") == 1
    urls = [row["url"] for row in rows]
    assert any("Annual%20Report%202025" in url for url in urls)
    assert any("Annual%20Report%202024" in url for url in urls)
    assert any("1H2025%20SGX%20Results%20Announcement.pdf" in url for url in urls)
    assert all("links.sgx.com" in url for url in urls)


def test_merge_ir_allowlist_filings_bootstraps_empty_g13_si_index(tmp_path: Path):
    """Empty G13.SI filings_index.json must gain IR rows for library sti measurability."""
    from value_investor.research.filings import merge_ir_allowlist_filings

    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    (filings_dir / "filings_index.json").write_text(
        json.dumps({"filings": [], "summary": {"total": 0, "with_body": 0}}),
        encoding="utf-8",
    )

    meta = merge_ir_allowlist_filings("G13.SI", filings_dir)
    assert meta["added"] >= 1
    assert meta["total_allowlist"] == 3

    payload = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    assert int(payload["summary"]["total"]) == 3
    assert "ir_allowlist" in payload["sources_used"]


def test_parked_source_hunter_g13_si_sti_has_fetchable_ir():
    """eng-20261115-03: G13.SI (Genting Singapore) has live-fetchable SGX statutory PDF filings."""
    assert "G13.SI" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("G13.SI")
    assert len(rows) == 3
    urls = [row["url"] for row in rows]
    assert all("links.sgx.com" in url for url in urls)
    annual_url = next(url for url in urls if "Annual%20Report%202025" in url)
    body = _live_fetch_filing_body(annual_url)
    assert len(body) >= 50000
    assert "genting singapore" in body.lower()


def test_ir_allowlist_period_classifies_g13_si_1h2025_results_slug():
    """eng-20261115-03: GENS 1H2025 SGX slug must map to interim (not other)."""
    assert (
        _ir_allowlist_period_from_url(
            "https://links.sgx.com/1.0.0/corporate-announcements/ICQRGNBFANVDT4A4/854607_GENS%201H2025%20SGX%20Results%20Announcement.pdf"
        )
        == "interim"
    )


def test_filing_source_surface_g13_si_ir_allowlist_direct_eng_20261115_03():
    """eng-20261115-03: sti G13.SI no_key_bodies must gain ir_allowlist_direct surface."""
    from value_investor.research.filings import filing_source_surface, ir_allowlist_direct_eligible

    assert ir_allowlist_direct_eligible("G13.SI")
    assert filing_source_surface("sti", "G13.SI") == "asia_filings+ir_allowlist_direct"


def test_fetch_filings_ir_allowlist_sti_5e2_si_builtins(tmp_path: Path):
    """sti 5E2.SI zero_body — Seatrium SGX FY2025 annual + 1H2026 interim statutory PDFs."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("5E2.SI", path=allowlist_path)
    assert len(rows) == 2
    assert all(row["source"] == "ir_allowlist" for row in rows)
    urls = [row["url"] for row in rows]
    assert any("880042_Seatrium_AGM%202026_AR.pdf" in url for url in urls)
    assert any("898060_1H2026%20Interim%20Financial%20Statements.pdf" in url for url in urls)
    assert sum(1 for row in rows if row["period"] == "annual") == 1
    assert sum(1 for row in rows if row["period"] == "interim") == 1
    assert "5E2.SI" not in PARKED_SOURCE_HUNTER_SKIP


def test_ir_allowlist_period_classifies_5e2_si_agm_ar_slug():
    """Seatrium AGM*_AR slug must map to annual (not other)."""
    assert (
        _ir_allowlist_period_from_url(
            "https://links.sgx.com/1.0.0/corporate-announcements/VT3AYY5ZC44RU0T7/880042_Seatrium_AGM%202026_AR.pdf"
        )
        == "annual"
    )
    assert (
        _ir_allowlist_period_from_url(
            "https://links.sgx.com/1.0.0/corporate-announcements/ZM0D35B0EV95QEGD/898060_1H2026%20Interim%20Financial%20Statements.pdf"
        )
        == "interim"
    )


def test_merge_ir_allowlist_filings_bootstraps_empty_5e2_si_index(tmp_path: Path):
    """Empty 5E2.SI filings_index.json must gain IR rows for the next sti deepen."""
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    (filings_dir / "filings_index.json").write_text(
        json.dumps({"filings": [], "summary": {"total": 0, "with_body": 0}}),
        encoding="utf-8",
    )

    meta = merge_ir_allowlist_filings("5E2.SI", filings_dir)
    assert meta["added"] == 2
    assert meta["total_allowlist"] == 2

    payload = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    assert int(payload["summary"]["total"]) == 2
    assert "ir_allowlist" in payload["sources_used"]


def test_filing_source_surface_5e2_si_ir_allowlist_direct():
    """sti 5E2.SI zero_body must gain ir_allowlist_direct so the next deepen refetches."""
    from value_investor.research.filings import filing_source_surface, ir_allowlist_direct_eligible

    assert ir_allowlist_direct_eligible("5E2.SI")
    assert filing_source_surface("sti", "5E2.SI") == "asia_filings+ir_allowlist_direct"


def test_parked_source_hunter_5e2_si_sti_has_fetchable_ir():
    """5E2.SI (Seatrium) has live-fetchable SGX FY2025 annual and 1H2026 interim PDFs."""
    assert "5E2.SI" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("5E2.SI")
    assert len(rows) == 2
    by_period = {row["period"]: row for row in rows}
    annual = _live_fetch_filing_body(by_period["annual"]["url"])
    interim = _live_fetch_filing_body(by_period["interim"]["url"])
    assert len(annual) >= 50000
    assert "seatrium" in annual.lower()
    assert "annual report" in annual.lower()
    valid, reason = _validate_ir_allowlist_body_content(
        by_period["annual"], annual, ticker="5E2.SI"
    )
    assert valid, reason
    assert len(interim) >= 5000
    assert "seatrium" in interim.lower()
    assert "six months ended" in interim.lower()
    valid, reason = _validate_ir_allowlist_body_content(
        by_period["interim"], interim, ticker="5E2.SI"
    )
    assert valid, reason


def test_parked_source_hunter_skip_0001_hk_hang_seng():
    """eng-20261210-06: 0001.HK leftover IWB is Globe and Mail news shell, not missing HKEX filings."""
    assert "0001.HK" in PARKED_SOURCE_HUNTER_SKIP
    reason = PARKED_SOURCE_HUNTER_SKIP["0001.HK"]
    assert "Globe and Mail" in reason
    assert "google_news_asia" in reason
    assert "hkex_direct" in reason
    assert fetch_filings_ir_allowlist("0001.HK") == []


def test_parked_source_hunter_skip_0968_hk_hang_seng():
    """eng-20261017-11: 0968.HK leftover IWB is bot-gated TipRanks news, not missing HKEX filings."""
    assert "0968.HK" in PARKED_SOURCE_HUNTER_SKIP
    reason = PARKED_SOURCE_HUNTER_SKIP["0968.HK"]
    assert "TipRanks" in reason
    assert "google_news_asia" in reason
    assert "hkex_direct" in reason
    assert fetch_filings_ir_allowlist("0968.HK") == []


def test_parked_source_hunter_skip_2331_hk_hang_seng():
    """eng-20261018-01: 2331.HK leftover IWB is Simply Wall Street shells, not missing HKEX filings."""
    assert "2331.HK" in PARKED_SOURCE_HUNTER_SKIP
    reason = PARKED_SOURCE_HUNTER_SKIP["2331.HK"]
    assert "Simply Wall Street" in reason
    assert "google_news_asia" in reason
    assert "hkex_direct" in reason
    assert fetch_filings_ir_allowlist("2331.HK") == []


def test_parked_source_hunter_skip_9961_hk_hang_seng():
    """eng-20261021-03: 9961.HK leftover IWB is third-party news shells, not missing HKEX filings."""
    assert "9961.HK" in PARKED_SOURCE_HUNTER_SKIP
    reason = PARKED_SOURCE_HUNTER_SKIP["9961.HK"]
    assert "google_news_asia" in reason
    assert "hkex_direct" in reason
    assert "investors.trip.com" in reason
    assert fetch_filings_ir_allowlist("9961.HK") == []


def test_parked_source_hunter_skip_0941_hk_hang_seng():
    """eng-20261021-05: 0941.HK leftover IWB is Simply Wall Street shell, not missing HKEX filings."""
    assert "0941.HK" in PARKED_SOURCE_HUNTER_SKIP
    reason = PARKED_SOURCE_HUNTER_SKIP["0941.HK"]
    assert "Simply Wall Street" in reason
    assert "google_news_asia" in reason
    assert "hkex_direct" in reason
    assert fetch_filings_ir_allowlist("0941.HK") == []


def test_parked_source_hunter_skip_0175_hk_hang_seng():
    """eng-20261030-01: 0175.HK leftover IWB is bot-gated TipRanks news, not missing HKEX filings."""
    assert "0175.HK" in PARKED_SOURCE_HUNTER_SKIP
    reason = PARKED_SOURCE_HUNTER_SKIP["0175.HK"]
    assert "TipRanks" in reason
    assert "google_news_asia" in reason
    assert "hkex_direct" in reason
    assert fetch_filings_ir_allowlist("0175.HK") == []


def test_parked_source_hunter_skip_0883_hk_hang_seng():
    """eng-20261030-02: 0883.HK leftover IWB is bot-gated TipRanks news, not missing HKEX filings."""
    assert "0883.HK" in PARKED_SOURCE_HUNTER_SKIP
    reason = PARKED_SOURCE_HUNTER_SKIP["0883.HK"]
    assert "TipRanks" in reason
    assert "google_news_asia" in reason
    assert "hkex_direct" in reason
    assert fetch_filings_ir_allowlist("0883.HK") == []


def test_parked_source_hunter_skip_2020_hk_hang_seng():
    """eng-20261101-05: 2020.HK leftover IWB is misattributed scanx news, not missing HKEX filings."""
    assert "2020.HK" in PARKED_SOURCE_HUNTER_SKIP
    reason = PARKED_SOURCE_HUNTER_SKIP["2020.HK"]
    assert "scanx.trade" in reason
    assert "google_news_asia" in reason
    assert "hkex_direct" in reason
    assert fetch_filings_ir_allowlist("2020.HK") == []


def test_parked_source_hunter_skip_0027_hk_hang_seng():
    """eng-20261220-09: 0027.HK leftover IWB is AD HOC NEWS shell, not missing HKEX filings."""
    assert "0027.HK" in PARKED_SOURCE_HUNTER_SKIP
    reason = PARKED_SOURCE_HUNTER_SKIP["0027.HK"]
    assert "AD HOC NEWS" in reason
    assert "google_news_asia" in reason
    assert "hkex_direct" in reason
    assert fetch_filings_ir_allowlist("0027.HK") == []


def test_fetch_filings_ir_allowlist_1109_hk_builtins_eng_20261018_05(tmp_path: Path):
    """eng-20261018-05: hang_seng parked 1109.HK — HKEX annual/interim statutory PDF seeds."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("1109.HK", path=allowlist_path)
    assert len(rows) == 3
    assert all(row["source"] == "ir_allowlist" for row in rows)
    assert sum(1 for row in rows if row["period"] == "annual") == 1
    assert sum(1 for row in rows if row["period"] == "interim") == 2
    urls = [row["url"] for row in rows]
    assert all("hkexnews.hk" in url for url in urls)
    assert any("2026042800937.pdf" in url for url in urls)
    assert any("2026092400694.pdf" in url for url in urls)
    assert any("2025092601132.pdf" in url for url in urls)


def test_merge_ir_allowlist_filings_bootstraps_empty_1109_hk_index(tmp_path: Path):
    """Empty 1109.HK filings_index.json must gain IR rows for library hang_seng measurability."""
    from value_investor.research.filings import merge_ir_allowlist_filings

    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    (filings_dir / "filings_index.json").write_text(
        json.dumps({"filings": [], "summary": {"total": 0, "with_body": 0}}),
        encoding="utf-8",
    )

    meta = merge_ir_allowlist_filings("1109.HK", filings_dir)
    assert meta["added"] == 3
    assert meta["total_allowlist"] == 3

    payload = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    assert int(payload["summary"]["total"]) == 3
    assert "ir_allowlist" in payload["sources_used"]


def test_parked_source_hunter_1109_hk_hang_seng_has_fetchable_ir():
    """eng-20261018-05: 1109.HK (China Resources Land) has live-fetchable HKEX statutory PDFs."""
    from value_investor.research.filings import _ESEF_ENTITY_SEARCH_ALIASES

    assert "1109.HK" not in PARKED_SOURCE_HUNTER_SKIP
    # Opaque listconews filenames fail the hunter title gate without issuer aliases.
    aliases = _ESEF_ENTITY_SEARCH_ALIASES.get("1109") or ()
    assert any("China Resources Land" in alias for alias in aliases)
    rows = fetch_filings_ir_allowlist("1109.HK")
    assert len(rows) == 3
    annual_row = next(row for row in rows if row["period"] == "annual")
    body = _live_fetch_filing_body(annual_row["url"], min_len=50000)
    valid, reason = _validate_ir_allowlist_body_content(annual_row, body, ticker="1109.HK")
    assert valid, reason


def test_ir_allowlist_period_classifies_n2iu_si_2qfy_sgxnet_slugs():
    """eng-20261016-02: 2QFY* SGXNet slugs must map to interim (not annual fy token)."""
    assert (
        _ir_allowlist_period_from_url(
            "https://links.sgx.com/1.0.0/corporate-announcements/RSO9M5FJCQ0PWK0I/864566_20251022_MPACT%202QFY2526%20SGXNet.pdf"
        )
        == "interim"
    )
    assert (
        _ir_allowlist_period_from_url(
            "https://links.sgx.com/1.0.0/corporate-announcements/CFWDF8Y9LG5KO2LJ/822876_20241024_MPACT%202QFY2425%20SGXNet.pdf"
        )
        == "interim"
    )


def test_fetch_filings_ir_allowlist_smi_unmeasured_builtins_eng_20261003_02(tmp_path: Path):
    """eng-20261003-02: smi buy-tier unmeasured — IR PDF seeds when ESEF/news discovery is empty."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    pghn_rows = fetch_filings_ir_allowlist("PGHN.SW", path=allowlist_path)
    assert len(pghn_rows) == 3
    assert all(row["source"] == "ir_allowlist" for row in pghn_rows)
    assert sum(1 for row in pghn_rows if row["period"] == "annual") >= 2
    assert any(row["period"] == "interim" for row in pghn_rows)

    ro_rows = fetch_filings_ir_allowlist("RO.SW", path=allowlist_path)
    assert len(ro_rows) == 2
    assert all(row["source"] == "ir_allowlist" for row in ro_rows)
    assert any(row["period"] == "annual" for row in ro_rows)
    assert any(row["period"] == "interim" for row in ro_rows)

    pghn_urls = [row["url"] for row in pghn_rows]
    assert any("annual-report-2025.pdf" in url for url in pghn_urls)
    assert any("pghn-interim-report-2026.pdf" in url for url in pghn_urls)
    assert any("annual-results-presentation-2025.pdf" in url for url in pghn_urls)

    ro_urls = [row["url"] for row in fetch_filings_ir_allowlist("RO.SW", path=allowlist_path)]
    assert any("rocheannualreport2025.pdf" in url for url in ro_urls)
    assert any("hy25e.pdf" in url for url in ro_urls)


def test_fetch_filings_ir_allowlist_cfr_sw_empty_discovery_eng_20261227_05(tmp_path: Path):
    """eng-20261227-05: smi CFR.SW unmeasured — richemont.com IR seeds when allowlist file is empty."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("CFR.SW", path=allowlist_path)
    assert len(rows) == 3
    assert all(row["source"] == "ir_allowlist" for row in rows)
    assert sum(1 for row in rows if row["period"] == "annual") >= 2
    assert any(row["period"] == "interim" for row in rows)

    urls = [row["url"] for row in rows]
    assert any("richemont-fy26-annual-report.pdf" in url for url in urls)
    assert any("richemont-fy27-interim-report-en.pdf" in url for url in urls)
    assert any("richemont-fy26-annual-results-presentation-en.pdf" in url for url in urls)


def test_merge_ir_allowlist_filings_bootstraps_empty_cfr_sw_index_eng_20261227_05(tmp_path: Path):
    """eng-20261227-05: empty CFR.SW filings_index must gain IR rows for library smi gap-closure refetch."""
    from value_investor.research.filings import merge_ir_allowlist_filings

    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    (filings_dir / "filings_index.json").write_text(
        json.dumps({"filings": [], "summary": {"total": 0, "with_body": 0}}),
        encoding="utf-8",
    )

    meta = merge_ir_allowlist_filings("CFR.SW", filings_dir)
    assert meta["added"] >= 1
    assert meta["total_allowlist"] >= 3

    payload = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    assert int(payload["summary"]["total"]) >= 3
    assert "ir_allowlist" in payload["sources_used"]


def test_ir_allowlist_period_classifies_roche_hy25_slug():
    """eng-20261003-02: opaque Roche CDN half-year slug maps to interim."""
    assert (
        _ir_allowlist_period_from_url("https://assets.roche.com/f/176343/x/2d95c66259/hy25e.pdf")
        == "interim"
    )


def test_merge_ir_allowlist_filings_bootstraps_empty_pghn_sw_index(tmp_path: Path):
    """Empty PGHN.SW filings_index.json must gain IR rows for library smi measurability."""
    from value_investor.research.filings import merge_ir_allowlist_filings

    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    (filings_dir / "filings_index.json").write_text(
        json.dumps({"filings": [], "summary": {"total": 0, "with_body": 0}}),
        encoding="utf-8",
    )

    meta = merge_ir_allowlist_filings("PGHN.SW", filings_dir)
    assert meta["added"] >= 1
    assert meta["total_allowlist"] >= 3

    payload = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    assert int(payload["summary"]["total"]) >= 3
    assert "ir_allowlist" in payload["sources_used"]


def test_fetch_filings_ir_allowlist_pghn_sw_third_pdf_live_eng_20261027_01():
    """eng-20261027-01: PGHN.SW third IR PDF clears library thin_body (≥3 bodied filings)."""
    rows = fetch_filings_ir_allowlist("PGHN.SW")
    presentation = next(
        row
        for row in rows
        if row["period"] == "annual" and "annual-results-presentation-2025.pdf" in row["url"]
    )
    body = fetch_filing_body(presentation["url"])
    assert body and len(body) > 5000
    valid, reason = _validate_ir_allowlist_body_content(presentation, body, ticker="PGHN.SW")
    assert valid, reason


@patch("value_investor.research.filings.fetch_filing_body")
def test_refetch_ir_allowlist_pghn_sw_merges_third_row_eng_20261027_02(mock_fetch, tmp_path: Path):
    """eng-20261027-02: two bodied IR rows must merge/fetch the FY2025 results deck (library ≥3)."""
    mock_fetch.return_value = (
        "Partners Group consolidated net income assets under management "
        "annual results presentation " * 40
    )
    rows = fetch_filings_ir_allowlist("PGHN.SW")
    assert len(rows) == 3
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    bodied = [{**row, "has_body": True} for row in rows[:2]]
    (filings_dir / "filings_index.json").write_text(
        json.dumps(
            {
                "filings": bodied,
                "summary": {"with_body": 2, "total": 2},
            }
        ),
        encoding="utf-8",
    )
    result = refetch_ir_allowlist_filing_bodies(
        filings_dir,
        "PGHN.SW",
        company_name="Partners Group Holding AG",
        max_bodies=5,
    )
    assert int(result.get("merge", {}).get("added") or 0) >= 1
    assert result["with_body_after"] >= 3
    assert result["fetched"] >= 1
    payload = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    assert int(payload["summary"]["total"]) >= 3
    assert int(payload["summary"]["with_body"]) >= 3


def test_sanitize_http_url_preserves_plus_in_query():
    """ESEF entity search uses urlencode spaces as ``+``; must not become literal ``%2B``."""
    from value_investor.research.filings import _sanitize_http_url

    raw = "https://filings.xbrl.org/api/entities?filter%5Bname%5D=SKF+Group&page%5Bsize%5D=8"
    cleaned = _sanitize_http_url(raw)
    assert "SKF%2BGroup" not in cleaned
    assert "SKF+Group" in cleaned or "SKF%20Group" in cleaned


@patch("value_investor.research.filings._http_get")
def test_esef_resolve_identifier_skips_cached_lei_without_packages(mock_get, tmp_path: Path):
    """Wrong GLEIF subsidiary LEI with zero ESEF packages must fall through to name search."""
    from value_investor.research.filings import _esef_resolve_identifier

    wrong_lei = "636700IK9V7O68VGRA55"
    good_lei = "894500JU9WRAJQOVBI12"
    id_path = tmp_path / "ids.json"
    id_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "issuers": {
                    "SKF-B.ST": {
                        "lei": wrong_lei,
                        "lei_name": "SKF Vertevo AB",
                        "source": "gleif",
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    def _fake_get(url: str, **kwargs):
        if f"filter%5Bentity.identifier%5D={wrong_lei}" in url or f"identifier]={wrong_lei}" in url:
            return json.dumps({"data": []}).encode("utf-8")
        if "/entities?" in url and "SKF" in url:
            return json.dumps(
                {
                    "data": [
                        {
                            "attributes": {
                                "identifier": good_lei,
                                "name": "SKF Group",
                            }
                        }
                    ]
                }
            ).encode("utf-8")
        if f"filter%5Bentity.identifier%5D={good_lei}" in url:
            return json.dumps({"data": [{"attributes": {"period_end": "2024-12-31"}}]}).encode(
                "utf-8"
            )
        raise AssertionError(f"unexpected url {url}")

    mock_get.side_effect = _fake_get
    resolved = _esef_resolve_identifier(
        "AB SKF (publ)",
        ticker="SKF-B.ST",
        identifier_map_path=id_path,
    )
    assert resolved == good_lei


def test_fetch_filings_ir_allowlist_omxs30_unmeasured_builtins_eng_20261003_03(tmp_path: Path):
    """eng-20261003-03: omxs30 buy-tier unmeasured — IR PDF seeds when ESEF/GLEIF miss."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    sand = fetch_filings_ir_allowlist("SAND.ST", path=allowlist_path)
    assert len(sand) == 2
    assert all(row["source"] == "ir_allowlist" for row in sand)
    assert any(row["period"] == "annual" for row in sand)
    assert any(row["period"] == "interim" for row in sand)
    assert any("entire-en-svk-ar25.pdf" in row["url"] for row in sand)

    skf = fetch_filings_ir_allowlist("SKF-B.ST", path=allowlist_path)
    assert len(skf) == 1
    assert skf[0]["source"] == "ir_allowlist"
    assert "SKF_ASR_2025" in skf[0]["url"]


def test_merge_ir_allowlist_filings_bootstraps_empty_sand_st_index(tmp_path: Path):
    """Empty SAND.ST filings_index.json must gain IR rows for library omxs30 measurability."""
    from value_investor.research.filings import merge_ir_allowlist_filings

    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    (filings_dir / "filings_index.json").write_text(
        json.dumps({"filings": [], "summary": {"total": 0, "with_body": 0}}),
        encoding="utf-8",
    )

    meta = merge_ir_allowlist_filings("SAND.ST", filings_dir)
    assert meta["added"] >= 1
    assert meta["total_allowlist"] >= 2

    payload = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    assert int(payload["summary"]["total"]) >= 2
    assert "ir_allowlist" in payload["sources_used"]


def test_fetch_filings_ir_allowlist_hang_seng_unmeasured_builtins_eng_20261001_01(
    tmp_path: Path,
):
    """eng-20261001-01: hang_seng buy-tier unmeasured — 6618/0101/0291 HKEX annual PDF seeds."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    for ticker in ("6618.HK", "0101.HK", "0291.HK"):
        rows = fetch_filings_ir_allowlist(ticker, path=allowlist_path)
        assert rows, ticker
        assert all(row["source"] == "ir_allowlist" for row in rows)
        assert any(row["period"] == "annual" for row in rows)
        assert any("hkexnews.hk" in row["url"] for row in rows)


def test_merge_ir_allowlist_filings_bootstraps_empty_6618_hk_index(tmp_path: Path):
    """Empty 6618.HK filings_index.json must gain IR rows for library hang_seng measurability."""
    from value_investor.research.filings import merge_ir_allowlist_filings

    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    (filings_dir / "filings_index.json").write_text(
        json.dumps({"filings": [], "summary": {"total": 0, "with_body": 0}}),
        encoding="utf-8",
    )

    meta = merge_ir_allowlist_filings("6618.HK", filings_dir)
    assert meta["added"] >= 3
    assert meta["total_allowlist"] >= 3

    payload = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    assert int(payload["summary"]["total"]) >= 3
    assert "ir_allowlist" in payload["sources_used"]


def test_fetch_filings_ir_allowlist_6618_hk_interim_seeds_eng_20261007_01(tmp_path: Path):
    """eng-20261007-01: 6618.HK IR allowlist must seed interim HKEX PDFs for thin library memos."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("6618.HK", path=allowlist_path)
    assert len(rows) >= 3
    assert any(row["period"] == "annual" for row in rows)
    assert sum(1 for row in rows if row["period"] == "interim") >= 2
    assert all("hkexnews.hk" in row["url"] for row in rows)


def test_ir_allowlist_6618_hk_hkex_pdfs_pass_title_gate_eng_20261024_01():
    """eng-20261024-01: opaque HKEX slugs must bodied via IR refetch (title token aliases)."""
    from value_investor.research.filings import (
        _ESEF_ENTITY_SEARCH_ALIASES,
        _fetch_ir_allowlist_body,
    )

    aliases = _ESEF_ENTITY_SEARCH_ALIASES.get("6618") or ()
    assert any("JD Health" in alias for alias in aliases)

    interim_url = "https://www.hkexnews.hk/listedco/listconews/sehk/2026/0813/2026081300236.pdf"
    row = {
        "id": "ir_c61e4577256acf9f",
        "url": interim_url,
        "period": "interim",
        "source": "ir_allowlist",
        "headline": "IR allowlist document — 2026081300236.pdf",
    }
    body, source = _fetch_ir_allowlist_body(row, ticker="6618.HK")
    if not body:
        pytest.skip("HKEX PDF body fetch unavailable (network) — retry later")
    assert source
    assert len(body) >= 40000
    assert "jd health" in body.lower()


def test_filings_index_hkex_direct_gap_detects_6618_stale_discovery_index():
    """eng-20261007-01: listing-only merge without hkex_direct is a library gap."""
    from value_investor.research.filings import filings_index_hkex_direct_gap

    stale = {
        "sources_used": ["google_news_asia", "ir_allowlist"],
        "summary": {"total": 2, "with_body": 1},
    }
    assert filings_index_hkex_direct_gap(stale)

    healthy = {
        "sources_used": ["hkex_direct", "ir_allowlist"],
        "summary": {"total": 11, "with_body": 11},
    }
    assert not filings_index_hkex_direct_gap(healthy)


@patch("value_investor.research.filings.ingest_filings")
def test_ensure_hkex_direct_filings_ingested_runs_for_stale_6618_index(mock_ingest, tmp_path: Path):
    """eng-20261007-01: ensure_hkex re-ingests when HKEX direct feed never merged."""
    from value_investor.research.filings import ensure_hkex_direct_filings_ingested

    mock_ingest.return_value = {
        "filings_summary": {"total": 11, "with_body": 11},
        "filings_sources": ["hkex_direct", "ir_allowlist"],
    }
    sources_dir = tmp_path / "sources"
    filings_dir = sources_dir / "filings"
    filings_dir.mkdir(parents=True)
    (filings_dir / "filings_index.json").write_text(
        json.dumps(
            {
                "ticker": "6618.HK",
                "sources_used": ["ir_allowlist"],
                "summary": {"total": 1, "with_body": 1},
                "filings": [],
            }
        ),
        encoding="utf-8",
    )

    out = ensure_hkex_direct_filings_ingested(
        sources_dir,
        ticker="6618.HK",
        company_name="JD Health International Inc.",
        market="hang_seng",
        deepen_history=True,
    )
    assert not out.get("skipped")
    assert out["with_body_after"] == 11
    mock_ingest.assert_called_once()


def test_merge_ir_allowlist_filings_bootstraps_empty_1099_hk_index(tmp_path: Path):
    """Empty 1099.HK filings_index.json must gain IR rows for library hang_seng measurability."""
    from value_investor.research.filings import merge_ir_allowlist_filings

    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    (filings_dir / "filings_index.json").write_text(
        json.dumps({"filings": [], "summary": {"total": 0, "with_body": 0}}),
        encoding="utf-8",
    )

    meta = merge_ir_allowlist_filings("1099.HK", filings_dir)
    assert meta["added"] >= 1
    assert meta["total_allowlist"] >= 2

    payload = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    assert int(payload["summary"]["total"]) >= 2
    assert "ir_allowlist" in payload["sources_used"]


def test_sec_edgar_supplement_allowed_hang_seng_petrochina_and_byd_electronic():
    from value_investor.research.filings import _sec_edgar_supplement_allowed

    assert _sec_edgar_supplement_allowed("0857.HK", "PetroChina Company Limited")
    assert _sec_edgar_supplement_allowed(
        "0285.HK", "BYD Electronic (International) Company Limited"
    )


def test_fetch_filings_ir_allowlist_euro_depth_bas_de_builtins(tmp_path: Path):
    """Regression: BAS.DE awaiting_periodic_report — report.basf.com FY2025 annual PDF."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("BAS.DE", path=allowlist_path)
    assert len(rows) == 1
    assert all(row["source"] == "ir_allowlist" for row in rows)
    assert rows[0]["period"] == "annual"
    assert "report.basf.com" in rows[0]["url"]
    assert "basf-ar25.pdf" in rows[0]["url"]


def test_fetch_filings_ir_allowlist_euro_depth_essity_b_st_builtins(tmp_path: Path):
    """Regression: ESSITY-B.ST awaiting_periodic_report — essity.com FY2025 annual PDF."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("ESSITY-B.ST", path=allowlist_path)
    assert len(rows) == 1
    assert all(row["source"] == "ir_allowlist" for row in rows)
    assert rows[0]["period"] == "annual"
    assert "essity.com" in rows[0]["url"]
    assert "Annual-Report-2025" in rows[0]["url"]


def test_fetch_filings_ir_allowlist_euro_depth_dte_de_builtins(tmp_path: Path):
    """Regression: DTE.DE awaiting_periodic_report — report.telekom.com FY2025 entire annual PDF."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("DTE.DE", path=allowlist_path)
    assert len(rows) == 1
    assert all(row["source"] == "ir_allowlist" for row in rows)
    assert rows[0]["period"] == "annual"
    assert "report.telekom.com" in rows[0]["url"]
    assert "entire-dtag-ar25.pdf" in rows[0]["url"]


def test_fetch_filings_ir_allowlist_dax_dhl_de_builtins(tmp_path: Path):
    """Regression: DHL.DE awaiting_periodic_report — reporting-hub.group.dhl.com FY2025 annual PDF."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("DHL.DE", path=allowlist_path)
    assert len(rows) == 1
    assert all(row["source"] == "ir_allowlist" for row in rows)
    assert rows[0]["period"] == "annual"
    assert "reporting-hub.group.dhl.com" in rows[0]["url"]
    assert "DHL-Group-2025-Annual-Report.pdf" in rows[0]["url"]


def test_fetch_filings_ir_allowlist_dax_sie_de_builtins(tmp_path: Path):
    """Regression: SIE.DE awaiting_periodic_report — EQS FY2025 annual + Q1 FY2026 earnings PDFs."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("SIE.DE", path=allowlist_path)
    assert len(rows) == 2
    assert all(row["source"] == "ir_allowlist" for row in rows)
    urls = [row["url"] for row in rows]
    assert any("DE0007236101-JA-2024-EQ-E-00.pdf" in url for url in urls)
    assert any("DE0007236101-Q1-2025-EQ-E-00.pdf" in url for url in urls)
    assert sum(1 for row in rows if row["period"] == "annual") == 1
    assert sum(1 for row in rows if row["period"] == "interim") == 1


def test_fetch_filings_ir_allowlist_dax_mtx_de_builtins_eng_20261113_01(tmp_path: Path):
    """eng-20261113-01: MTX.DE buy_tier_no_key_bodies — mtu.de FY2025 annual + H1-2025 interim PDFs."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("MTX.DE", path=allowlist_path)
    assert len(rows) == 2
    assert all(row["source"] == "ir_allowlist" for row in rows)
    urls = [row["url"] for row in rows]
    assert any("MTUAeroEnginesAG_AnnualReport_2025" in url for url in urls)
    assert any("2025_H1_Finanzbericht2025_EN" in url for url in urls)
    assert sum(1 for row in rows if row["period"] == "annual") == 1
    assert sum(1 for row in rows if row["period"] == "interim") == 1


def test_fetch_filings_ir_allowlist_atx_cai_vi_builtins(tmp_path: Path):
    """eng-20261021-08: CAI.VI awaiting_periodic_report — caimmo.com FY2025 annual + H1 2026 interim PDFs."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("CAI.VI", path=allowlist_path)
    assert len(rows) == 2
    assert all(row["source"] == "ir_allowlist" for row in rows)
    urls = [row["url"] for row in rows]
    assert all("caimmo.com/fileadmin/documents/Finanzberichte/" in url for url in urls)
    assert any("CAImmo-Annual-Report-2025-final.pdf" in url for url in urls)
    assert any("CAImmo-Interim-Financial-Report-as-at-30-June-2026.pdf" in url for url in urls)
    assert sum(1 for row in rows if row["period"] == "annual") == 1
    assert sum(1 for row in rows if row["period"] == "interim") == 1


def test_fetch_filings_ir_allowlist_euro_depth_krx_ir_builtins(tmp_path: Path):
    """Regression: KRX.IR awaiting_periodic_report — Kingspan FY2025 annual + H1 2026 interim PDFs."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("KRX.IR", path=allowlist_path)
    assert len(rows) == 2
    assert all(row["source"] == "ir_allowlist" for row in rows)
    urls = [row["url"] for row in rows]
    assert any(
        "annual-report.kingspan.com" in url and "KS_AR25_Financial_Statements.pdf" in url
        for url in urls
    )
    assert any("kgr-interim-statement-hy-2026.pdf" in url for url in urls)
    assert sum(1 for row in rows if row["period"] == "annual") == 1
    assert sum(1 for row in rows if row["period"] == "interim") == 1


def test_fetch_filings_ir_allowlist_iseq20_gl9_ir_builtins(tmp_path: Path):
    """Regression: GL9.IR awaiting_periodic_report — glanbia.com FY2025 annual + HY26 results PDFs."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("GL9.IR", path=allowlist_path)
    assert len(rows) == 2
    assert all(row["source"] == "ir_allowlist" for row in rows)
    urls = [row["url"] for row in rows]
    assert any("Glanbia-Annual-Report-2025.pdf" in url for url in urls)
    assert any("Glanbia-HY26-Results.pdf" in url for url in urls)
    assert sum(1 for row in rows if row["period"] == "annual") == 1
    assert sum(1 for row in rows if row["period"] == "interim") == 1


def test_fetch_filings_ir_allowlist_euro_depth_jmt_ls_builtins(tmp_path: Path):
    """Regression: JMT.LS awaiting_periodic_report — reports.jeronimomartins.com FY2025 annual PDF."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("JMT.LS", path=allowlist_path)
    assert len(rows) == 1
    assert all(row["source"] == "ir_allowlist" for row in rows)
    assert rows[0]["period"] == "annual"
    assert "reports.jeronimomartins.com" in rows[0]["url"]
    assert "entire-jeronimomartins-ar25.pdf" in rows[0]["url"]


def test_fetch_filings_ir_allowlist_psi20_galp_ls_builtins(tmp_path: Path):
    """Regression: GALP.LS awaiting_periodic_report — galp.com/corp FY25 results + 1Q/2Q26 reports."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("GALP.LS", path=allowlist_path)
    assert len(rows) == 3
    assert all(row["source"] == "ir_allowlist" for row in rows)
    urls = [row["url"] for row in rows]
    assert any("Results_4Q25.pdf" in url for url in urls)
    assert any("2Q26 Report.pdf" in url for url in urls)
    assert any("1Q26 Report.pdf" in url for url in urls)
    assert sum(1 for row in rows if row["period"] == "annual") == 1
    assert sum(1 for row in rows if row["period"] == "interim") == 2


def test_fetch_filings_ir_allowlist_ibex35_rep_mc_builtins(tmp_path: Path):
    """Regression: REP.MC no_key_bodies — repsol.com FY2025 annual + H1/2Q26 statutory PDFs."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("REP.MC", path=allowlist_path)
    assert len(rows) == 3
    assert all(row["source"] == "ir_allowlist" for row in rows)
    urls = [row["url"] for row in rows]
    assert all("repsol.com/content/dam/repsol-corporate" in url for url in urls)
    assert any("consolidated-annual-financial-report-2025.pdf" in url for url in urls)
    assert any("interim-consolidated-management-report-first-half-2026.pdf" in url for url in urls)
    assert sum(1 for row in rows if row["period"] == "annual") == 1
    assert sum(1 for row in rows if row["period"] == "interim") == 2


def test_fetch_filings_ir_allowlist_ibex35_log_mc_builtins(tmp_path: Path):
    """Regression: LOG.MC awaiting_periodic_report — logista.com FY26 consolidated + H1 interim PDFs."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("LOG.MC", path=allowlist_path)
    assert len(rows) == 2
    assert all(row["source"] == "ir_allowlist" for row in rows)
    urls = [row["url"] for row in rows]
    assert all("logista.com/content/dam/documents/logista-corporate" in url for url in urls)
    assert any("Consolidated%20Report" in url and "FY26" in url for url in urls)
    assert any("H126.pdf" in url for url in urls)
    assert sum(1 for row in rows if row["period"] == "annual") == 1
    assert sum(1 for row in rows if row["period"] == "interim") == 1


def test_load_ir_url_allowlist_canonicalizes_dte_de_dead_urls(tmp_path: Path):
    """Dead blob/publications URLs in research_ir_urls.json map to live FY2025 annual report PDF."""
    dead_pdf = (
        "https://www.telekom.com/resource/blob/1101986/"
        "912628a6116bb7b1ecdfc36b578d66ef/dt-25-annual-report-data.pdf"
    )
    dead_html = "https://www.telekom.com/en/investor-relations/publications"
    live = _BUILTIN_IR_URLS["DTE.DE"][0]
    path = tmp_path / "ir.json"
    path.write_text(json.dumps({"urls": {"DTE.DE": [dead_pdf, dead_html]}}), encoding="utf-8")
    mapping = load_ir_url_allowlist(path)
    assert live in mapping["DTE.DE"]
    assert dead_pdf not in mapping["DTE.DE"]
    assert dead_html not in mapping["DTE.DE"]
    assert mapping["DTE.DE"].count(live) == 1
    rows = fetch_filings_ir_allowlist("DTE.DE", path=path)
    assert len(rows) == 1
    assert rows[0]["url"] == live


def test_esef_entity_variants_include_aedifica_and_assa_abloy():
    from value_investor.research.filings import _esef_entity_name_variants

    aed = _esef_entity_name_variants("Aedifica NV/SA", ticker="AED.BR")
    assert any("Aedifica" in v for v in aed)
    assa = _esef_entity_name_variants("ASSA ABLOY AB (publ)", ticker="ASSA-B.ST")
    assert any("ASSA ABLOY" in v for v in assa)


@patch("value_investor.research.filings._http_get")
def test_fetch_filing_body_treats_pdf_query_string_as_pdf(mock_get):
    """Regression: IR PDFs with ?VersionId= must not be parsed as HTML."""
    mock_get.return_value = b"%PDF-1.4 fake pdf body " + (b"x" * 400)
    url = (
        "https://www.randstad.com/s3fs-media/rscom/public/2026-02/"
        "Randstad_Annual_Report_2025_F.pdf?VersionId=abc123"
    )
    with patch(
        "value_investor.research.filings._extract_filing_document_text",
        return_value="Randstad consolidated income statement " + ("x" * 400),
    ) as mock_extract:
        body = fetch_filing_body(url)
    assert body
    mock_extract.assert_called_once()
    assert mock_extract.call_args[0][1] == "application/pdf"


def test_fetch_filings_ir_allowlist_euro_depth_periphery_builtins(tmp_path: Path):
    """Regression: STOXX/periphery names with no ESEF/news hits carry IR allowlist rows."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    cases = {
        "VOE.VI": "voestalpine.com",
        "BAS.DE": "report.basf.com",
        "ESSITY-B.ST": "essity.com",
        "VIG.VI": "group.vig",
        "APAM.AS": "aperam.com",
        "POST.VI": "post.at",
        "OMV.VI": "reports.omv.com",
        "NVG.LS": "thenavigatorcompany.com",
        "JMT.LS": "reports.jeronimomartins.com",
        "KRX.IR": "annual-report.kingspan.com",
        "GALP.LS": "galp.com/corp",
        "DQ7A.IR": "donegaligroup.com",
        "NBA.LS": "novabase.com",
        "MUV2.DE": "munichre.com",
        "DOC.VI": "doco.com",
        "STR.VI": "strabag.com",
        "VOLV-B.ST": "volvogroup.com",
        "GVR.IR": "glenveagh.ie",
        "PHIA.AS": "philips.com",
        "HEIA.AS": "theheinekencompany.com",
        "UCB.BR": "ucb.com",
        "TTE.PA": "totalenergies.com",
        "ABI.BR": "sec.gov/Archives/edgar/data/1668717",
        "BN.PA": "danone.com",
        "EL.PA": "essilorluxottica.com",
        "IFX.DE": "infineon.com",
        "AGS.BR": "ctfassets.net",
        "HEI.DE": "heidelbergmaterials.com",
        "DTG.DE": "eqs-news.com",
        "FRE.DE": "fresenius.com",
        "HNR1.DE": "eqs-news.com",
        "HEN3.DE": "eqs.com",
        "VOW3.DE": "volkswagen-group.com",
        "DHL.DE": "reporting-hub.group.dhl.com",
    }
    for ticker, host_fragment in cases.items():
        rows = fetch_filings_ir_allowlist(ticker, path=allowlist_path)
        assert rows, ticker
        assert all(row["source"] == "ir_allowlist" for row in rows)
        assert any(host_fragment in row["url"] for row in rows), ticker


def test_fetch_filings_ir_allowlist_post_vi_q1_3_2026_interim(tmp_path: Path):
    """POST.VI no_key_bodies — FY2025 annual plus the Q1–3 2026 interim report."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("POST.VI", path=allowlist_path)
    assert len(rows) == 2
    assert all(row["source"] == "ir_allowlist" for row in rows)
    by_period = {row["period"]: row["url"] for row in rows}
    assert by_period["annual"].endswith("AustrianPost_Annual_Report_2025.pdf")
    assert by_period["interim"].endswith("Q1-3-2026-Austrian-Post-Interim-Report.pdf")


def test_google_news_drops_recirculated_austrian_post_q1_2012():
    """The bodiless Q1 2012 Wiener Börse hit is not a current interim."""
    from value_investor.research.filings import (
        _drop_stale_google_news_rows,
        _google_news_results_year_is_stale,
    )

    headline = (
        "EANS-Adhoc: Österreichische Post AG / AUSTRIAN POST Q1 2012: "
        "Revenue growth (+6.0%) and earnings improvement (EBITDA +7.0%) in Q1 - Wiener Börse"
    )
    published = "2026-08-25T04:45:02+00:00"
    assert _google_news_results_year_is_stale(headline, published)
    assert not _google_news_results_year_is_stale(
        "Österreichische Post AG Q1-3 2026 Interim Results",
        "2026-11-12T07:00:00+00:00",
    )
    kept = _drop_stale_google_news_rows(
        [
            {
                "source": "google_news_euro",
                "headline": headline,
                "published_at": published,
                "period": "interim",
                "has_body": False,
            },
            {
                "source": "ir_allowlist",
                "headline": "IR allowlist document — Q1-3-2026-Austrian-Post-Interim-Report.pdf",
                "published_at": None,
                "period": "interim",
                "has_body": True,
            },
        ]
    )
    assert len(kept) == 1
    assert kept[0]["source"] == "ir_allowlist"


@patch("value_investor.research.filings._http_get")
def test_fetch_filings_google_news_skips_stale_results_year(mock_get):
    rss = """<?xml version="1.0"?>
    <rss><channel>
      <item>
        <title>EANS-Adhoc: Österreichische Post AG / AUSTRIAN POST Q1 2012: Revenue growth - Wiener Börse</title>
        <link>https://news.google.com/rss/articles/stale</link>
        <pubDate>Tue, 25 Aug 2026 04:45:02 GMT</pubDate>
      </item>
      <item>
        <title>Österreichische Post AG Q1-3 2026 Interim Results</title>
        <link>https://news.google.com/rss/articles/current</link>
        <pubDate>Thu, 12 Nov 2026 07:00:00 GMT</pubDate>
      </item>
    </channel></rss>"""
    mock_get.return_value = rss.encode()
    rows = fetch_filings_google_news(
        company_name="Österreichische Post AG",
        ticker="POST.VI",
        lookback_days=400,
    )
    headlines = [row["headline"] for row in rows]
    assert not any("2012" in headline for headline in headlines)
    assert any("Q1-3 2026" in headline for headline in headlines)


@patch("value_investor.research.filings._fetch_filings_investegate_company_for_epic")
def test_fetch_filings_investegate_c5h_ir_resolves_via_crn_epic(mock_fetch):
    mock_fetch.side_effect = lambda *, epic, max_items: (
        [
            {
                "id": "ig_crn_annual",
                "source": "investegate_direct",
                "headline": "Cairn Homes Plc: Annual Report and Notice of Annual General Meeting",
                "published_at": "2026-03-30T00:00:00+00:00",
                "url": "https://www.investegate.co.uk/announcement/eqs/cairn-homes-cdi---crn/annual-report/1",
                "period": "annual",
            }
        ]
        if epic == "CRN"
        else []
    )
    rows = fetch_filings_investegate_company(ticker="C5H.IR", company_name="Cairn Homes plc")
    assert len(rows) == 1
    assert mock_fetch.call_args_list[-1].kwargs["epic"] == "CRN"


@patch("value_investor.research.filings._http_get")
def test_esef_entity_search_skf_ab_resolves_via_group_alias(mock_get, tmp_path: Path):
    entity_payload = {
        "data": [{"attributes": {"identifier": "894500JU9WRAJQOVBI12", "name": "SKF Group"}}]
    }
    filings_payload = {
        "data": [
            {
                "attributes": {
                    "period_end": "2025-12-31",
                    "report_url": "/894500JU9WRAJQOVBI12/reports/skf-2025.xhtml",
                }
            }
        ]
    }

    def _fake_get(url: str, **kwargs):
        if "/entities?" in url:
            return json.dumps(entity_payload).encode("utf-8")
        return json.dumps(filings_payload).encode("utf-8")

    mock_get.side_effect = _fake_get
    rows = fetch_filings_esef_direct(
        company_name="SKF AB",
        ticker="SKF-B.ST",
        identifier_map_path=tmp_path / "empty.json",
    )
    assert len(rows) == 1
    assert rows[0]["source"] == "esef_direct"
    called = [
        str(args[0]) if args else str(kwargs.get("url") or "")
        for args, kwargs in mock_get.call_args_list
    ]
    assert any("/entities?" in url for url in called)


def test_esef_entity_variants_include_periphery_aliases_and_strip_bv():
    from value_investor.research.filings import (
        _esef_country_hint,
        _esef_entity_name_variants,
    )

    assert _esef_country_hint("PHIA.AS") == "NL"
    assert _esef_country_hint("ANDR.VI") == "AT"
    variants = _esef_entity_name_variants("Koninklijke Philips N.V.", ticker="PHIA.AS")
    assert any("Philips" in v for v in variants)
    stripped = _esef_entity_name_variants("Randstad N.V.", ticker="RAND.AS")
    assert any(v == "Randstad" for v in stripped)


@patch("value_investor.research.filings._http_get")
def test_esef_entity_search_retries_without_country_filter(mock_get, tmp_path: Path):
    empty = {"data": []}
    entity_payload = {
        "data": [{"attributes": {"identifier": "529900D6BF99LW9R2E68", "name": "SAP SE"}}]
    }
    filings_payload = {
        "data": [
            {
                "attributes": {
                    "period_end": "2024-12-31",
                    "report_url": "/529900/example/reports/sap-2024.xhtml",
                }
            }
        ]
    }
    calls: list[str] = []

    def _fake_get(url: str, **kwargs):
        calls.append(url)
        if "/entities?" in url and "filter%5Bcountry%5D" in url:
            return json.dumps(empty).encode("utf-8")
        if "/entities?" in url:
            return json.dumps(entity_payload).encode("utf-8")
        return json.dumps(filings_payload).encode("utf-8")

    mock_get.side_effect = _fake_get
    rows = fetch_filings_esef_direct(
        company_name="SAP SE",
        ticker="SAP.DE",
        identifier_map_path=tmp_path / "empty.json",
    )
    assert len(rows) == 1
    assert any("filter%5Bcountry%5D" in u for u in calls)
    assert any("/entities?" in u and "filter%5Bcountry%5D" not in u for u in calls)


@patch("value_investor.research.filings._http_get")
def test_esef_entity_search_retries_without_country_on_http_400(mock_get, tmp_path: Path):
    """Regression: filings.xbrl.org no longer accepts filter[country] (HTTP 400)."""
    import urllib.error

    entity_payload = {
        "data": [
            {
                "attributes": {
                    "identifier": "7245009EAAUUQJ0U4T57",
                    "name": "Randstad N.V.",
                }
            }
        ]
    }
    filings_payload = {
        "data": [
            {
                "attributes": {
                    "period_end": "2025-12-31",
                    "report_url": "/7245009EAAUUQJ0U4T57/2025/reports/rand-2025.xhtml",
                }
            }
        ]
    }
    calls: list[str] = []

    def _fake_get(url: str, **kwargs):
        calls.append(url)
        if "/entities?" in url and "filter%5Bcountry%5D" in url:
            raise urllib.error.HTTPError(url, 400, "BAD REQUEST", {}, None)
        if "/entities?" in url:
            return json.dumps(entity_payload).encode("utf-8")
        return json.dumps(filings_payload).encode("utf-8")

    mock_get.side_effect = _fake_get
    rows = fetch_filings_esef_direct(
        company_name="Randstad N.V.",
        ticker="RAND.AS",
        identifier_map_path=tmp_path / "empty.json",
    )
    assert len(rows) == 1
    assert rows[0]["source"] == "esef_direct"
    assert any("filter%5Bcountry%5D" in u for u in calls)
    assert any("/entities?" in u and "filter%5Bcountry%5D" not in u for u in calls)


@patch("value_investor.research.filings._http_get")
def test_fetch_filings_esef_direct_uses_cached_lei_when_name_would_miss(mock_get, tmp_path: Path):
    """AED.BR name search is empty on filings.xbrl.org; builtin LEI still finds packages."""
    filings_payload = {
        "data": [
            {
                "attributes": {
                    "period_end": "2023-12-31",
                    "report_url": (
                        "/529900DTKNXL0AXQFN28/2023-12-31/ESEF/BE/1/"
                        "529900DTKNXL0AXQFN28-2023-12-31-en/reports/"
                        "529900DTKNXL0AXQFN28-2023-12-31-en.xhtml"
                    ),
                }
            },
            {
                "attributes": {
                    "period_end": "2023-12-31",
                    "report_url": (
                        "/529900DTKNXL0AXQFN28/2023-12-31/ESEF/BE/0/"
                        "529900DTKNXL0AXQFN28-2023-12-31-nl/reports/"
                        "529900DTKNXL0AXQFN28-2023-12-31-nl.xhtml"
                    ),
                }
            },
            {
                "attributes": {
                    "period_end": "2022-12-31",
                    "report_url": (
                        "/529900DTKNXL0AXQFN28/2022-12-31/ESEF/BE/1/"
                        "529900DTKNXL0AXQFN28-2022-12-31-en/reports/"
                        "529900DTKNXL0AXQFN28-2022-12-31-en.xhtml"
                    ),
                }
            },
        ]
    }
    calls: list[str] = []

    def _fake_get(url: str, **kwargs):
        calls.append(url)
        if "/entities?" in url:
            return json.dumps({"data": []}).encode("utf-8")
        return json.dumps(filings_payload).encode("utf-8")

    mock_get.side_effect = _fake_get
    rows = fetch_filings_esef_direct(
        company_name="Aedifica NV/SA",
        ticker="AED.BR",
        lookback_days=800,
        official_annual_floor=2,
        identifier_map_path=tmp_path / "empty.json",
        now=datetime(2026, 9, 5, tzinfo=UTC),
    )
    assert len(rows) == 2
    assert {row["period_end"] for row in rows} == {"2023-12-31", "2022-12-31"}
    assert all(row["entity_identifier"] == "529900DTKNXL0AXQFN28" for row in rows)
    assert all("-en.xhtml" in row["url"] for row in rows)
    assert not any("/entities?" in url for url in calls)
    assert any("filter%5Bentity.identifier%5D=529900DTKNXL0AXQFN28" in url for url in calls)


@patch("value_investor.research.filings._http_get")
def test_fetch_filings_esef_direct_lookback_keeps_recent_without_floor(mock_get):
    filings_payload = {
        "data": [
            {
                "attributes": {
                    "period_end": "2025-12-31",
                    "report_url": "/529900D6BF99LW9R2E68/2025/reports/sap-2025-en.xhtml",
                }
            },
            {
                "attributes": {
                    "period_end": "2022-12-31",
                    "report_url": "/529900D6BF99LW9R2E68/2022/reports/sap-2022-en.xhtml",
                }
            },
        ]
    }

    def _fake_get(url: str, **kwargs):
        if "/entities?" in url:
            return json.dumps(
                {"data": [{"attributes": {"identifier": "529900D6BF99LW9R2E68"}}]}
            ).encode("utf-8")
        return json.dumps(filings_payload).encode("utf-8")

    mock_get.side_effect = _fake_get
    rows = fetch_filings_esef_direct(
        company_name="SAP SE",
        ticker="SAP.DE",
        lookback_days=800,
        official_annual_floor=2,
        now=datetime(2026, 9, 5, tzinfo=UTC),
    )
    assert [row["period_end"] for row in rows] == ["2025-12-31"]


def test_fetch_filings_ir_allowlist_rand_as_builtins(tmp_path: Path):
    """Regression: RAND.AS unmeasured when ESEF/news miss — IR allowlist seeds bodies."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("RAND.AS", path=allowlist_path)
    assert rows
    assert all(row["source"] == "ir_allowlist" for row in rows)
    assert any("randstad.com" in row["url"] for row in rows)


def test_sec_edgar_supplement_rejects_rand_as_homonym():
    """RAND.AS must not pull Rand Capital Corp SEC filings (CIK homonym on RAND)."""
    assert _sec_edgar_supplement_allowed("RAND.AS", "Randstad N.V.") is False


@patch("value_investor.research.filings.fetch_filings_euro_news", return_value=[])
@patch("value_investor.research.filings.fetch_filings_investegate_company", return_value=[])
@patch("value_investor.research.filings.fetch_filing_body", return_value=None)
@patch("value_investor.research.filings.fetch_filings_esef_direct")
@patch("value_investor.research.filings.fetch_filings_ir_allowlist")
def test_ingest_filings_euro_depth_rand_as_indexes_esef_and_ir(
    mock_ir,
    mock_esef,
    _mock_body,
    _mock_investegate,
    _mock_news,
    tmp_path: Path,
):
    mock_esef.return_value = [
        {
            "id": "esefrand2025",
            "source": "esef_direct",
            "headline": "ESEF report period end 2025-12-31",
            "published_at": "2025-12-31T00:00:00+00:00",
            "url": "https://filings.xbrl.org/7245009EAAUUQJ0U4T57/2025/reports/rand-2025.xhtml",
            "period": "annual",
            "has_body": False,
        }
    ]
    mock_ir.return_value = [
        {
            "id": "irrand2025",
            "source": "ir_allowlist",
            "headline": "Randstad annual report 2025 (PDF)",
            "published_at": None,
            "url": "https://www.randstad.com/s3fs-media/rscom/public/2026-02/Randstad_Annual_Report_2025_F.pdf",
            "period": "annual",
            "has_body": False,
        }
    ]
    meta = ingest_filings(
        ticker="RAND.AS",
        company_name="Randstad N.V.",
        sources_dir=tmp_path,
        market="euro_depth",
    )
    summary = meta.get("filings_summary") or {}
    assert int(summary.get("total") or 0) > 0
    index = json.loads(Path(meta["filings_index_path"]).read_text(encoding="utf-8"))
    assert "esef_direct" in index["sources_used"]
    assert "ir_allowlist" in index["sources_used"]
    assert "sec_edgar" not in index["sources_used"]


@patch("value_investor.research.filings.fetch_filings_euro_news", return_value=[])
@patch("value_investor.research.filings.fetch_filings_investegate_company", return_value=[])
@patch("value_investor.research.filings.fetch_filings_esef_direct", return_value=[])
@patch("value_investor.research.filings.fetch_filings_belgium_official", return_value=[])
@patch("value_investor.research.filings.fetch_filing_body", return_value=None)
@patch("value_investor.research.filings.fetch_filings_ir_allowlist")
def test_ingest_filings_euro_depth_aed_br_indexes_ir_allowlist(
    mock_ir,
    _mock_body,
    _mock_belgium,
    _mock_esef,
    _mock_investegate,
    _mock_news,
    tmp_path: Path,
):
    mock_ir.return_value = [
        {
            "id": "iraed2025",
            "source": "ir_allowlist",
            "headline": "Aedifica 2025 annual report (PDF)",
            "published_at": None,
            "url": "https://aedifica.eu/wp-content/uploads/2026/03/AEDIFICA-RA25_EN_2026-03-24b.pdf",
            "period": "annual",
            "has_body": False,
        }
    ]
    meta = ingest_filings(
        ticker="AED.BR",
        company_name="Aedifica NV/SA",
        sources_dir=tmp_path,
        market="euro_depth",
    )
    summary = meta.get("filings_summary") or {}
    assert int(summary.get("total") or 0) > 0
    index = json.loads(Path(meta["filings_index_path"]).read_text(encoding="utf-8"))
    assert "ir_allowlist" in index["sources_used"]


@patch("value_investor.research.filings.fetch_filings_euro_news", return_value=[])
@patch("value_investor.research.filings.fetch_filings_investegate_company", return_value=[])
@patch("value_investor.research.filings.fetch_filings_esef_direct", return_value=[])
@patch("value_investor.research.filings.fetch_filing_body", return_value=None)
@patch("value_investor.research.filings.fetch_filings_ir_allowlist", return_value=[])
@patch("value_investor.research.filings.fetch_filings_belgium_official")
def test_ingest_filings_euro_depth_aed_br_indexes_belgium_official(
    mock_belgium,
    _mock_ir,
    _mock_body,
    _mock_esef,
    _mock_investegate,
    _mock_news,
    tmp_path: Path,
):
    mock_belgium.return_value = [
        {
            "id": "beaed2025",
            "source": "belgium_official",
            "headline": "Aedifica annual financial report 2025",
            "published_at": "2026-03-24T00:00:00+00:00",
            "url": "https://live.euronext.com/sites/default/files/aedifica-2025-annual.pdf",
            "period": "annual",
            "has_body": False,
        }
    ]
    meta = ingest_filings(
        ticker="AED.BR",
        company_name="Aedifica NV/SA",
        sources_dir=tmp_path,
        market="euro_depth",
    )
    summary = meta.get("filings_summary") or {}
    assert int(summary.get("total") or 0) > 0
    index = json.loads(Path(meta["filings_index_path"]).read_text(encoding="utf-8"))
    assert "belgium_official" in index["sources_used"]


@patch("value_investor.research.filings.fetch_filings_euro_news", return_value=[])
@patch("value_investor.research.filings.fetch_filings_investegate_company", return_value=[])
@patch("value_investor.research.filings.fetch_filing_body", return_value=None)
@patch("value_investor.research.filings.fetch_filings_esef_direct")
@patch("value_investor.research.filings.fetch_filings_ir_allowlist")
def test_ingest_filings_euro_depth_assa_b_st_indexes_esef_and_ir(
    mock_ir,
    mock_esef,
    _mock_body,
    _mock_investegate,
    _mock_news,
    tmp_path: Path,
):
    mock_esef.return_value = [
        {
            "id": "esefassa2024",
            "source": "esef_direct",
            "headline": "ESEF report period end 2024-12-31",
            "published_at": "2024-12-31T00:00:00+00:00",
            "url": "https://filings.xbrl.org/549300YECS8HKCIMMB67/2024-12-31/ESEF/SE/1/ASSAABLOY-2024-12-31-0-sv/reports/ASSAABLOY-2024-12-31-0-sv.xhtml",
            "period": "annual",
            "has_body": False,
        }
    ]
    mock_ir.return_value = [
        {
            "id": "irassa2025",
            "source": "ir_allowlist",
            "headline": "ASSA ABLOY Annual Report 2025 (PDF)",
            "published_at": None,
            "url": "https://www.assaabloy.com/group/en/documents/investors/annual-reports/2025/Annual%20Report%202025.pdf",
            "period": "annual",
            "has_body": False,
        }
    ]
    meta = ingest_filings(
        ticker="ASSA-B.ST",
        company_name="ASSA ABLOY AB (publ)",
        sources_dir=tmp_path,
        market="euro_depth",
    )
    summary = meta.get("filings_summary") or {}
    assert int(summary.get("total") or 0) > 0
    index = json.loads(Path(meta["filings_index_path"]).read_text(encoding="utf-8"))
    assert "esef_direct" in index["sources_used"]
    assert "ir_allowlist" in index["sources_used"]


@patch("value_investor.research.filings.fetch_filings_euro_news", return_value=[])
@patch("value_investor.research.filings.fetch_filings_esef_direct", return_value=[])
@patch("value_investor.research.filings.fetch_filings_investegate_company", return_value=[])
@patch("value_investor.research.filings.fetch_filings_sec_edgar")
def test_ingest_filings_euro_depth_shell_as_indexes_sec_and_ir(
    mock_sec,
    _mock_investegate,
    _mock_esef,
    _mock_news,
    tmp_path: Path,
):
    mock_sec.return_value = [
        {
            "id": "sec1",
            "source": "sec_edgar",
            "headline": "20-F",
            "url": "https://www.sec.gov/Archives/edgar/data/1306965/000162828026017024/shel-20251231.htm",
            "period": "annual",
            "has_body": False,
        }
    ]
    meta = ingest_filings(
        ticker="SHELL.AS",
        company_name="Shell plc",
        sources_dir=tmp_path,
        market="euro_depth",
        deepen_history=False,
    )
    summary = meta.get("filings_summary") or {}
    assert int(summary.get("total") or 0) > 0
    mock_sec.assert_called_once()
    assert mock_sec.call_args.kwargs["ticker"] == "SHELL"


def test_prune_orphaned_filing_bodies(tmp_path: Path):
    filings_dir = tmp_path / "filings"
    bodies_dir = filings_dir / "bodies"
    bodies_dir.mkdir(parents=True)
    (bodies_dir / "keepme.txt").write_text("Vinci SA annual results", encoding="utf-8")
    (bodies_dir / "orphan.txt").write_text("Dollar General", encoding="utf-8")
    index = {
        "filings": [
            {
                "id": "keepme",
                "has_body": True,
                "body_path": str(bodies_dir / "keepme.txt"),
            }
        ]
    }
    (filings_dir / "filings_index.json").write_text(json.dumps(index), encoding="utf-8")
    result = prune_orphaned_filing_bodies(filings_dir)
    assert result["removed"] == 1
    assert (bodies_dir / "keepme.txt").exists()
    assert not (bodies_dir / "orphan.txt").exists()


def test_scrub_misattributed_filing_rows(tmp_path: Path):
    bodies_dir = tmp_path / "bodies"
    bodies_dir.mkdir()
    bad_path = bodies_dir / "badid.txt"
    bad_path.write_text("Dollar General Corporation 10-Q", encoding="utf-8")
    rows = [
        {
            "id": "badid",
            "has_body": True,
            "body_path": str(bad_path),
            "headline": "10-Q",
        }
    ]
    cleaned = _scrub_misattributed_filing_rows(
        rows,
        bodies_dir,
        company_name="Vinci SA",
        ticker="DG.PA",
    )
    assert cleaned[0]["has_body"] is False
    assert not bad_path.exists()


def test_filter_misattributed_keeps_sec_when_supplement_validated():
    rows = [
        {
            "id": "sec1",
            "source": "sec_edgar",
            "form": "20-F",
            "headline": "20-F: FORM 20-F",
        }
    ]
    with patch(
        "value_investor.research.filings._sec_edgar_supplement_allowed",
        return_value=True,
    ):
        kept = filter_misattributed_filings(
            rows,
            company_name="SAP SE",
            ticker="SAP.DE",
            regime="euro_filings",
        )
    assert len(kept) == 1


def test_issuer_matches_sec_name_exact():
    assert _issuer_matches_sec_name("SAP SE", "SAP SE", "SAP.DE") is True


@patch("value_investor.research.filings.fetch_filings_amf_direct", return_value=[])
@patch("value_investor.research.filings.fetch_filings_esef_direct", return_value=[])
@patch("value_investor.research.filings.fetch_filings_ir_allowlist", return_value=[])
@patch("value_investor.research.filings._write_bodies")
@patch("value_investor.research.filings.enrich_filing_rows")
@patch("value_investor.research.filings.fetch_filings_investegate_company")
@patch("value_investor.research.filings.fetch_filings_euro_news")
def test_ingest_filings_euro_includes_investegate(
    mock_euro_news,
    mock_investegate,
    mock_enrich,
    mock_write_bodies,
    _mock_ir,
    _mock_esef,
    _mock_amf,
    tmp_path: Path,
):
    mock_euro_news.return_value = [
        {"id": "gn1", "source": "google_news_euro", "headline": "Results"}
    ]
    mock_investegate.return_value = [
        {"id": "ig1", "source": "investegate_direct", "headline": "Annual"}
    ]
    mock_enrich.side_effect = lambda rows, **_: rows
    mock_write_bodies.side_effect = lambda rows, *_a, **_k: rows

    ingest_filings(
        ticker="TTE.PA",
        company_name="TotalEnergies SE",
        sources_dir=tmp_path,
        market="euro_stoxx50",
    )
    mock_investegate.assert_called_once()
    mock_enrich.assert_called_once()


def test_headline_relevant_to_issuer_asx_suffix():
    assert headline_relevant_to_issuer(
        "Notification of cessation of securities - CSL",
        "CSL Limited",
        "CSL.AX",
    )


@patch("value_investor.research.filings._decode_google_news_article_url")
def test_resolve_google_news_publisher_url_uses_batchexecute(mock_decode):
    mock_decode.return_value = "https://announcements.asx.com.au/asxpdf/20250220/pdf/x.pdf"
    url = "https://news.google.com/rss/articles/CBMiabc?oc=5"
    assert resolve_google_news_publisher_url(url) == mock_decode.return_value
    mock_decode.assert_called_once_with(url)


@patch("value_investor.research.filings._http_get")
def test_resolve_asx_publisher_document_url_finds_markit_pdf(mock_get):
    from value_investor.research.filings import resolve_asx_publisher_document_url

    mock_get.return_value = (
        b'<a href="https://asx.api.markitdigital.com/asx-research/1.0/file/abc">PDF</a>'
    )
    landing = "https://www.marketindex.com.au/asx/wgx/announcements/foo"
    assert (
        resolve_asx_publisher_document_url(landing)
        == "https://asx.api.markitdigital.com/asx-research/1.0/file/abc"
    )


def test_enrich_global_filing_rows_resolves_google_news():
    from value_investor.research.filings import enrich_global_filing_rows

    rows = [
        {
            "source": "google_news_asx",
            "url": "https://news.google.com/rss/articles/CBMiabc?oc=5",
            "headline": "WGX ASX Half Year Results Summary - Market Index",
        }
    ]
    with patch(
        "value_investor.research.filings.resolve_google_news_publisher_url",
        return_value="https://announcements.asx.com.au/asxpdf/20250220/pdf/x.pdf",
    ):
        enriched = enrich_global_filing_rows(rows)
    assert enriched[0]["url"].endswith(".pdf")
    assert enriched[0]["source"] == "google_news_asx_resolved"


def test_merge_ir_allowlist_filings_adds_missing_rows(tmp_path: Path):
    allowlist_path = tmp_path / "ir_urls.json"
    allowlist_path.write_text(
        json.dumps(
            {
                "urls": {
                    "CUSTOM.L": [
                        "https://example.com/custom-trading-update-vfinal.pdf",
                    ]
                }
            }
        ),
        encoding="utf-8",
    )
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    (filings_dir / "filings_index.json").write_text(
        json.dumps({"filings": [], "summary": {"total": 0, "with_body": 0}}),
        encoding="utf-8",
    )

    result = merge_ir_allowlist_filings("CUSTOM.L", filings_dir, path=allowlist_path)
    assert result["added"] == 1
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    assert len(saved["filings"]) == 1
    assert saved["filings"][0]["source"] == "ir_allowlist"
    assert saved["filings"][0]["id"].startswith("ir_")


def test_refetch_ir_allowlist_filing_bodies_retries_failed_fetch(tmp_path: Path, monkeypatch):
    allowlist_path = tmp_path / "ir_urls.json"
    url = "https://example.com/custom-trading-update-vfinal.pdf"
    allowlist_path.write_text(json.dumps({"urls": {"CUSTOM.L": [url]}}), encoding="utf-8")
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    digest = "553f48faa4590e00"
    (filings_dir / "filings_index.json").write_text(
        json.dumps(
            {
                "filings": [
                    {
                        "id": f"ir_{digest}",
                        "source": "ir_allowlist",
                        "headline": "IR allowlist document",
                        "url": url,
                        "period": "other",
                        "has_body": False,
                        "body_path": None,
                        "priority": 130,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    attempts = {"count": 0}

    def fake_fetch(body_url):
        attempts["count"] += 1
        if attempts["count"] == 1:
            return None
        return (
            "Trading update revenue growth 2% to 4% and operating profit "
            "in the range of $720 million with dividend guidance." + ("x" * 220)
        )

    monkeypatch.setattr(
        "value_investor.research.filings.fetch_filing_body",
        fake_fetch,
    )
    monkeypatch.setattr(
        "value_investor.research.filings.fetch_filings_investegate_company",
        lambda **kwargs: [],
    )

    result = refetch_ir_allowlist_filing_bodies(
        filings_dir,
        "CUSTOM.L",
        max_bodies=5,
        max_retries=2,
        allowlist_path=allowlist_path,
    )
    assert result["attempted"] == 1
    assert result["fetched"] == 1
    assert result["retries_used"] == 1
    assert attempts["count"] == 2
    assert any(entry["outcome"] == "retry" for entry in result.get("retry_log") or [])
    assert any(entry["outcome"] == "fetched_pdf" for entry in result.get("retry_log") or [])
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    assert saved["filings"][0]["has_body"] is True
    assert (filings_dir / "bodies" / f"ir_{digest}.txt").exists()


def test_refetch_ir_allowlist_marks_failed_rows_unfetchable_and_skips(tmp_path: Path, monkeypatch):
    allowlist_path = tmp_path / "ir_urls.json"
    url = "https://example.com/dead-ir.pdf"
    allowlist_path.write_text(json.dumps({"urls": {"SLOW.PA": [url]}}), encoding="utf-8")
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    digest = __import__("hashlib").sha256(url.encode("utf-8")).hexdigest()[:16]
    (filings_dir / "filings_index.json").write_text(
        json.dumps(
            {
                "filings": [
                    {
                        "id": f"ir_{digest}",
                        "source": "ir_allowlist",
                        "headline": "IR allowlist document",
                        "url": url,
                        "period": "other",
                        "has_body": False,
                        "body_path": None,
                        "priority": 130,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    attempts = {"count": 0}

    def fake_fetch(_url):
        attempts["count"] += 1
        return None

    monkeypatch.setattr("value_investor.research.filings.fetch_filing_body", fake_fetch)
    monkeypatch.setattr(
        "value_investor.research.filings.fetch_filings_investegate_company",
        lambda **kwargs: [],
    )
    first = refetch_ir_allowlist_filing_bodies(
        filings_dir,
        "SLOW.PA",
        max_bodies=5,
        max_retries=1,
        allowlist_path=allowlist_path,
    )
    assert first["failed"] == 1
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    assert saved["filings"][0]["unfetchable"] is True
    after_first = attempts["count"]
    second = refetch_ir_allowlist_filing_bodies(
        filings_dir,
        "SLOW.PA",
        max_bodies=5,
        max_retries=1,
        allowlist_path=allowlist_path,
    )
    assert second["attempted"] == 0
    assert second["skipped_unfetchable"] >= 1
    assert attempts["count"] == after_first


def test_refetch_ir_allowlist_marks_removed_row_unfetchable_even_with_body(tmp_path: Path):
    stale = "https://www.bmv.com.mx/docs-pub/10-k/wrong-issuer.pdf"
    fresh = "https://www.sec.gov/Archives/edgar/data/1668717/000119312526088105/d65314d20f.htm"
    allowlist_path = tmp_path / "ir_urls.json"
    allowlist_path.write_text(json.dumps({"urls": {"FAKE.BR": [fresh]}}), encoding="utf-8")
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    (filings_dir / "filings_index.json").write_text(
        json.dumps(
            {
                "filings": [
                    {
                        "id": "ir_stale_bmv",
                        "source": "ir_allowlist",
                        "headline": "Wrong issuer 10-K",
                        "url": stale,
                        "period": "annual",
                        "has_body": True,
                        "body_path": "bodies/ir_stale_bmv.txt",
                        "priority": 80,
                    },
                    {
                        "id": "ir_fresh_20f",
                        "source": "ir_allowlist",
                        "headline": "20-F",
                        "url": fresh,
                        "period": "annual",
                        "has_body": True,
                        "body_path": "bodies/ir_fresh_20f.txt",
                        "priority": 130,
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    result = refetch_ir_allowlist_filing_bodies(
        filings_dir,
        "FAKE.BR",
        max_bodies=5,
        allowlist_path=allowlist_path,
    )
    assert result["attempted"] == 0
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    stale_row = next(row for row in saved["filings"] if row["url"] == stale)
    assert stale_row["unfetchable"] is True
    assert stale_row["unfetchable_reason"] == "allowlist_removed"
    assert stale_row["has_body"] is True


def test_refetch_residual_stops_at_deadline(tmp_path: Path, monkeypatch):
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    index = {
        "ticker": "ABI.BR",
        "company_name": "Anheuser-Busch InBev SA/NV",
        "filings": [
            {
                "id": "sec1",
                "source": "sec_edgar",
                "headline": "6-K: 6-K",
                "published_at": "2026-07-30T00:00:00+00:00",
                "url": "https://www.sec.gov/Archives/edgar/data/1668717/000119312526326285/d175040d6k.htm",
                "period": "interim",
                "has_body": False,
                "body_path": None,
                "priority": 80,
            }
        ],
    }
    (filings_dir / "filings_index.json").write_text(json.dumps(index), encoding="utf-8")
    monkeypatch.setattr(
        "value_investor.research.filings.enrich_filing_rows",
        lambda filings, **kwargs: list(filings),
    )

    def _boom(_url):
        raise AssertionError("deadline should skip residual fetch")

    monkeypatch.setattr("value_investor.research.filings.fetch_filing_body", _boom)
    result = refetch_residual_filing_bodies(
        filings_dir,
        ticker="ABI.BR",
        company_name="Anheuser-Busch InBev SA/NV",
        max_bodies=4,
        deadline_monotonic=0.0,
    )
    assert result["deadline_hit"] is True
    assert result["attempted"] == 0
    assert result["fetched"] == 0


def test_refetch_ir_allowlist_stops_at_deadline(tmp_path: Path, monkeypatch):
    allowlist_path = tmp_path / "ir_urls.json"
    url = "https://example.com/slow-ir.pdf"
    allowlist_path.write_text(json.dumps({"urls": {"SLOW.PA": [url]}}), encoding="utf-8")
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    (filings_dir / "filings_index.json").write_text(
        json.dumps({"filings": []}),
        encoding="utf-8",
    )
    merge_ir_allowlist_filings("SLOW.PA", filings_dir, path=allowlist_path)
    monkeypatch.setattr(
        "value_investor.research.filings.fetch_filing_body",
        lambda _url: None,
    )
    result = refetch_ir_allowlist_filing_bodies(
        filings_dir,
        "SLOW.PA",
        max_bodies=5,
        max_retries=2,
        allowlist_path=allowlist_path,
        deadline_monotonic=0.0,
    )
    assert result["deadline_hit"] is True
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    assert not saved["filings"][0].get("unfetchable")


def test_dg_pa_ir_allowlist_uses_vinci_pdfs_not_globenewswire_html():
    rows = fetch_filings_ir_allowlist("DG.PA")
    urls = [row["url"] for row in rows]
    assert len(urls) >= 4
    assert all("vinci.com" in url for url in urls)
    assert all("globenewswire.com/news-release" not in url for url in urls)
    assert any("2025-vinci-consolidated-financial-statements" in url for url in urls)
    assert any("first-quarter-2026-stable-revenue-increase-in-order-intake" in url for url in urls)


def test_fetch_filings_ir_allowlist_euro_depth_dg_pa_builtins(tmp_path: Path):
    """Regression: DG.PA parked IWB — vinci.com FY2025 accounts + H1/Q1 statutory PDFs."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("DG.PA", path=allowlist_path)
    assert len(rows) == 4
    assert all(row["source"] == "ir_allowlist" for row in rows)
    urls = [row["url"] for row in rows]
    assert any("2025-vinci-consolidated-financial-statements" in url for url in urls)
    assert any("2026-vinci_consolidated_interim_financial_statements" in url for url in urls)
    assert any("first-quarter-2026-stable-revenue-increase-in-order-intake" in url for url in urls)


def test_load_ir_url_allowlist_canonicalizes_dg_pa_dead_globenewswire_urls(tmp_path: Path):
    """Dead GlobeNewswire HTML URLs map to live vinci.com statutory PDFs."""
    dead_annual = (
        "https://www.globenewswire.com/news-release/2026/02/05/3233287/0/en/"
        "VINCI-2025-full-year-results-Outstanding-performance-record-free-cash-flow.html"
    )
    dead_q1 = (
        "https://www.globenewswire.com/news-release/2026/04/23/3280202/0/en/"
        "VINCI-FIRST-QUARTER-2026-STABLE-REVENUE-INCREASE-IN-ORDER-INTAKE.html"
    )
    live_annual = _BUILTIN_IR_URLS["DG.PA"][0]
    live_q1 = _BUILTIN_IR_URLS["DG.PA"][3]
    path = tmp_path / "ir.json"
    path.write_text(json.dumps({"urls": {"DG.PA": [dead_annual, dead_q1]}}), encoding="utf-8")
    mapping = load_ir_url_allowlist(path)
    assert live_annual in mapping["DG.PA"]
    assert live_q1 in mapping["DG.PA"]
    assert dead_annual not in mapping["DG.PA"]
    assert dead_q1 not in mapping["DG.PA"]


def test_refetch_ir_allowlist_migrates_dg_pa_dead_globenewswire_url(tmp_path: Path, monkeypatch):
    """Indexed unfetchable DG.PA GlobeNewswire annual row is rewritten to FY2025 accounts PDF."""
    dead = (
        "https://www.globenewswire.com/news-release/2026/02/05/3233287/0/en/"
        "VINCI-2025-full-year-results-Outstanding-performance-record-free-cash-flow.html"
    )
    live = _BUILTIN_IR_URLS["DG.PA"][0]
    allowlist_path = tmp_path / "ir_urls.json"
    allowlist_path.write_text(json.dumps({"urls": {"DG.PA": [live]}}), encoding="utf-8")
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    (filings_dir / "filings_index.json").write_text(
        json.dumps(
            {
                "filings": [
                    {
                        "id": "ir_5904e9509cae65e4",
                        "source": "ir_allowlist",
                        "headline": "IR allowlist document — VINCI-2025-full-year-results.html",
                        "url": dead,
                        "period": "annual",
                        "has_body": False,
                        "unfetchable": True,
                        "unfetchable_reason": "allowlist_removed",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    def fake_fetch(_row, *, ticker, company_name="", investegate_cache=None):
        return "Vinci SA consolidated income statement revenue operating income " * 20, "pdf"

    monkeypatch.setattr(
        "value_investor.research.filings._fetch_ir_allowlist_body",
        fake_fetch,
    )
    result = refetch_ir_allowlist_filing_bodies(
        filings_dir,
        "DG.PA",
        max_bodies=5,
        allowlist_path=allowlist_path,
    )
    assert result["fetched"] == 1
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    row = saved["filings"][0]
    assert row["url"] == live
    assert row.get("unfetchable") is not True
    assert row["has_body"] is True


def test_abi_br_ir_allowlist_uses_sec_ab_inbev_not_bmv():
    rows = fetch_filings_ir_allowlist("ABI.BR")
    urls = [row["url"] for row in rows]
    assert urls
    assert all("sec.gov/Archives/edgar/data/1668717" in url for url in urls)
    assert all("bmv.com.mx" not in url for url in urls)
    assert any("d65314d20f.htm" in url for url in urls)
    assert any("d142827dex991.htm" in url for url in urls)
    builtins = _BUILTIN_IR_URLS["ABI.BR"]
    assert all("bmv.com.mx" not in url for url in builtins)


def test_fetch_filings_ir_allowlist_itv_l(tmp_path: Path):
    """ITV.L IR results decks are allowlisted for segment/dividend/cash-flow gap-fill."""
    allowlist_path = tmp_path / "empty_ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    mapping = load_ir_url_allowlist(allowlist_path)
    assert "ITV.L" in mapping
    assert len(mapping["ITV.L"]) >= 3

    rows = fetch_filings_ir_allowlist("ITV.L", path=allowlist_path)
    assert len(rows) == 7
    assert all(row["source"] == "ir_allowlist" for row in rows)
    periods = {row["period"] for row in rows}
    assert "annual" in periods
    assert "interim" in periods
    assert "trading_update" in periods
    assert all("itvplc.com" in row["url"] for row in rows)
    assert any("2026-half-year-report" in row["url"] for row in rows)
    assert any("annual-report-2025" in row["url"] for row in rows)
    assert any("Q1%202026%20Trading%20Update" in row["url"] for row in rows)


def test_fetch_filings_ir_allowlist_imb_l(tmp_path: Path):
    """IMB.L HY26 statutory RNS PDF is allowlisted — IR hub is bot-gated; leftover IWB is own-shares."""
    allowlist_path = tmp_path / "empty_ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    mapping = load_ir_url_allowlist(allowlist_path)
    assert "IMB.L" in mapping
    assert len(mapping["IMB.L"]) == 1

    rows = fetch_filings_ir_allowlist("IMB.L", path=allowlist_path)
    assert len(rows) == 1
    assert rows[0]["source"] == "ir_allowlist"
    assert rows[0]["period"] == "interim"
    assert "rns-pdf.londonstockexchange.com" in rows[0]["url"]
    assert "8727D_1-2026-5-11.pdf" in rows[0]["url"]


def test_refetch_ir_allowlist_reconciles_imb_hy26_period(tmp_path: Path):
    """eng-20260921-07: bodied HY26 allowlist row is re-tagged interim on metadata sync."""
    allowlist_path = tmp_path / "empty_ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")
    filings_dir = tmp_path / "filings"
    bodies_dir = filings_dir / "bodies"
    bodies_dir.mkdir(parents=True)

    rows = fetch_filings_ir_allowlist("IMB.L", path=allowlist_path)
    hy_row = rows[0]
    body_text = (
        "REPORT FOR THE SIX MONTHS ENDED 31 MARCH 2026\n"
        "Tobacco net revenue growth of 1.5% supported by robust tobacco pricing.\n"
        "Adjusted earnings per share up 5.3% driven by adjusted operating profit growth.\n"
        "12-month free cash flow £2.6bn reflecting strong cash conversion of 98%.\n"
        + ("detail " * 80)
    )
    body_path = bodies_dir / f"{hy_row['id']}.txt"
    body_path.write_text(body_text, encoding="utf-8")
    (filings_dir / "filings_index.json").write_text(
        json.dumps(
            {
                "filings": [
                    {
                        **hy_row,
                        "period": "other",
                        "priority": 0,
                        "has_body": True,
                        "body_path": str(body_path),
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    result = refetch_ir_allowlist_filing_bodies(
        filings_dir,
        "IMB.L",
        company_name="Imperial Brands PLC",
        allowlist_path=allowlist_path,
    )
    assert result["attempted"] == 0
    assert result["ir_metadata_reconciled"] == 1

    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    row = saved["filings"][0]
    assert row["period"] == "interim"
    assert int(row["priority"] or 0) > 0
    assert saved["summary"]["interim"] == 1


def test_sanitize_filings_index_propagates_imperial_own_share_sibling(tmp_path: Path):
    """eng-20260921-07: Investegate HTML row inherits body from paired LSE PDF index entry."""
    filings_dir = tmp_path / "filings"
    bodies_dir = filings_dir / "bodies"
    bodies_dir.mkdir(parents=True)
    shared_id = "3931d5874e6930c7"
    body_path = bodies_dir / "9b71856df352508f.txt"
    body_path.write_text(
        "Imperial Brands PLC transaction in own shares programme update.\n" + ("purchase " * 60),
        encoding="utf-8",
    )
    pdf_url = "http://www.rns-pdf.londonstockexchange.com/rns/7010S_1-2026-8-28.pdf"
    html_url = (
        "https://www.investegate.co.uk/announcement/rns/imperial-brands--imb/"
        "transaction-in-own-shares/9746551"
    )
    (filings_dir / "filings_index.json").write_text(
        json.dumps(
            {
                "filings": [
                    {
                        "id": shared_id,
                        "source": "investegate_direct",
                        "headline": "Transaction in Own Shares",
                        "published_at": "2026-08-28T00:00:00+00:00",
                        "url": pdf_url,
                        "period": "other",
                        "has_body": True,
                        "body_path": str(body_path),
                    },
                    {
                        "id": shared_id,
                        "source": "investegate_direct",
                        "headline": "Transaction in Own Shares",
                        "published_at": "2026-08-28T00:00:00+00:00",
                        "url": html_url,
                        "period": "other",
                        "has_body": False,
                        "body_path": None,
                    },
                ]
            }
        ),
        encoding="utf-8",
    )

    result = sanitize_filings_index(
        filings_dir,
        company_name="Imperial Brands PLC",
        ticker="IMB.L",
    )
    assert result["with_body_after"] == 2
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    html_row = next(row for row in saved["filings"] if row["url"] == html_url)
    assert html_row["has_body"] is True
    assert html_row["body_path"] == str(body_path)


def test_propagate_shared_url_shel_ir_allowlist_inherits_sec_edgar_body(tmp_path: Path):
    """eng-20260922-04: IR allowlist SEC rows inherit bodies from sec_edgar siblings."""
    filings_dir = tmp_path / "filings"
    bodies_dir = filings_dir / "bodies"
    bodies_dir.mkdir(parents=True)
    sec_url = "https://www.sec.gov/Archives/edgar/data/1306965/000162828026017024/shel-20251231.htm"
    body_path = bodies_dir / "74018f3f90d5a582.txt"
    body_path.write_text(
        "Shell plc Form 20-F annual report consolidated financial statements.\n"
        + ("operations " * 80),
        encoding="utf-8",
    )
    (filings_dir / "filings_index.json").write_text(
        json.dumps(
            {
                "filings": [
                    {
                        "id": "ir_9e25fe48b60d5b55",
                        "source": "ir_allowlist",
                        "headline": "IR allowlist document — shel-20251231.htm",
                        "url": sec_url,
                        "period": "annual",
                        "has_body": False,
                        "body_path": None,
                    },
                    {
                        "id": "74018f3f90d5a582",
                        "source": "sec_edgar",
                        "headline": "20-F: 20-F",
                        "url": sec_url,
                        "period": "annual",
                        "has_body": True,
                        "body_path": str(body_path),
                        "entity_type": "consolidated",
                    },
                ]
            }
        ),
        encoding="utf-8",
    )

    result = sanitize_filings_index(
        filings_dir,
        company_name="Shell plc",
        ticker="SHEL.L",
    )
    assert result["with_body_after"] >= 1
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    annual_rows = [row for row in saved["filings"] if row.get("period") == "annual"]
    assert annual_rows
    assert all(row["has_body"] for row in annual_rows)
    assert any(str(row.get("body_path") or "") == str(body_path) for row in annual_rows)
    summary = saved["summary"]["period_coverage"]["annual"]
    assert summary["with_body"] == summary["total"]


def test_classify_rns_headline_shel_equivalent_dividend_payment_is_other():
    """eng-20260922-04: routine dividend payment RNS is not an interim results gap."""
    headline = "Shell plc Fourth Quarter 2024 Euro and GBP Equivalent Dividend Payments"
    assert classify_rns_headline(headline) == "other"
    assert classify_filing_period(headline) == "other"


def test_apply_headline_period_shel_acquisition_completion_stays_other_with_body_snippet():
    """eng-20261014-02: M&A completion must not inherit annual period from body OCR."""
    from value_investor.research.filings import filing_lacks_material_body

    headline = "Shell completes acquisition of ARC Resources"
    row = {
        "headline": headline,
        "source": "investegate_direct",
        "period": "other",
        "url": "https://www.investegate.co.uk/announcement/gnw/shell--shel/shell-completes-acquisition-of-arc-resources-/9752764",
    }
    body_snippet = (
        "Shell plc consolidated financial statements and full year results "
        "for the year ended 31 December 2025." + (" revenue " * 200)
    )
    refreshed = _apply_headline_period(dict(row), body_snippet=body_snippet)
    assert refreshed["period"] == "other"
    assert filing_lacks_material_body({**refreshed, "has_body": False}) is False


def test_merge_ir_allowlist_filings_shel_propagates_sec_edgar_bodies(tmp_path: Path):
    """eng-20261023-02: merge IR allowlist must inherit sec_edgar bodies for shared SEC URLs."""
    from value_investor.research.filings import merge_ir_allowlist_filings

    filings_dir = tmp_path / "filings"
    bodies_dir = filings_dir / "bodies"
    bodies_dir.mkdir(parents=True)
    sec_url = "https://www.sec.gov/Archives/edgar/data/1306965/000162828026017024/shel-20251231.htm"
    body_path = bodies_dir / "74018f3f90d5a582.txt"
    body_path.write_text("Shell Form 20-F consolidated.\n" + ("x" * 400), encoding="utf-8")
    (filings_dir / "filings_index.json").write_text(
        json.dumps(
            {
                "filings": [
                    {
                        "id": "ir_stub",
                        "source": "ir_allowlist",
                        "url": sec_url,
                        "period": "annual",
                        "has_body": False,
                    },
                    {
                        "id": "74018f3f90d5a582",
                        "source": "sec_edgar",
                        "url": sec_url,
                        "period": "annual",
                        "entity_type": "consolidated",
                        "has_body": True,
                        "body_path": str(body_path),
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    merge_ir_allowlist_filings("SHEL.L", filings_dir)
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    ir_row = next(row for row in saved["filings"] if row["id"] == "ir_stub")
    assert ir_row["has_body"] is True
    assert ir_row["body_path"] == str(body_path)
    sec_row = next(row for row in saved["filings"] if row["id"] == "74018f3f90d5a582")
    assert sec_row["has_body"] is True


def test_fetch_filings_ir_allowlist_shel_l_includes_q1_6k(tmp_path: Path):
    """SHEL.L built-in allowlist includes Q1 2026 6-K for interim gap-fill."""
    allowlist_path = tmp_path / "empty_ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")
    rows = fetch_filings_ir_allowlist("SHEL.L", path=allowlist_path)
    urls = [row["url"] for row in rows]
    assert len(urls) == 4
    assert any("shellq120266-k.htm" in url for url in urls)
    q1 = next(row for row in rows if "shellq120266-k.htm" in row["url"])
    assert q1["period"] == "interim"


def test_filing_lacks_material_body_excludes_routine_own_shares():
    """IMB.L leftover own-shares IWB must not count as a stubborn ingest gap."""
    from value_investor.research.filings import filing_lacks_material_body

    assert (
        filing_lacks_material_body(
            {
                "headline": "Transaction in Own Shares",
                "url": "http://www.rns-pdf.londonstockexchange.com/rns/5705V_1-2026-9-21.pdf",
                "has_body": False,
            }
        )
        is False
    )


def test_filing_lacks_material_body_excludes_hln_l_plural_own_shares_headline():
    """eng-20261230-05: HLN.L igc-20261230-01 — plural Transactions in Own Shares blocked gap closure."""
    from value_investor.research.filings import (
        filing_counts_toward_body_penetration,
        filing_lacks_material_body,
    )

    row = {
        "headline": "Transactions in Own Shares",
        "url": "https://www.investegate.co.uk/announcement/rns/haleon--hln/transactions-in-own-shares/9944824",
        "source": "investegate_direct",
        "period": "other",
        "has_body": False,
    }
    assert filing_lacks_material_body(row) is False
    assert filing_counts_toward_body_penetration(row) is False


def test_filing_lacks_material_body_excludes_kgf_ceo_appointment():
    """eng-20261023-03: KGF.L CEO appointment RNS must not block gap-closure verification."""
    from value_investor.research.filings import (
        filing_counts_toward_body_penetration,
        filing_lacks_material_body,
    )

    row = {
        "headline": "Kingfisher Appoints New CEO",
        "url": "https://www.investegate.co.uk/announcement/rns/kingfisher--kgf/kingfisher-appoints-new-ceo/9819911",
        "source": "investegate_direct",
        "period": "other",
        "has_body": False,
    }
    assert filing_lacks_material_body(row) is False
    assert filing_counts_toward_body_penetration(row) is False


def test_refetch_investegate_filing_bodies_kgf_ceo_appointment(tmp_path, monkeypatch):
    """eng-20261023-03: Investegate refetch can persist KGF.L CEO appointment body."""
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    row_id = "c684d8498b936644"
    ceo_url = (
        "https://www.investegate.co.uk/announcement/rns/kingfisher--kgf/"
        "kingfisher-appoints-new-ceo/9819911"
    )
    (filings_dir / "filings_index.json").write_text(
        json.dumps(
            {
                "ticker": "KGF.L",
                "company_name": "Kingfisher plc",
                "filings": [
                    {
                        "id": row_id,
                        "source": "investegate_direct",
                        "headline": "Kingfisher Appoints New CEO",
                        "published_at": "2026-10-13T00:00:00+00:00",
                        "url": ceo_url,
                        "period": "other",
                        "has_body": False,
                        "body_path": None,
                        "priority": 0,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    ceo_body = (
        "Disclaimer* Kingfisher PLC Kingfisher Appoints New CEO Sebastian Gundel appointed CEO. "
        + ("Board and strategy commentary. " * 40)
    )

    monkeypatch.setattr(
        "value_investor.research.filings.enrich_filing_rows",
        lambda rows, *, ticker, company_name: list(rows),
    )
    monkeypatch.setattr(
        "value_investor.research.filings._fetch_rns_filing_body_for_refetch",
        lambda url: (ceo_body, None) if url == ceo_url else (None, None),
    )
    result = refetch_investegate_filing_bodies(
        filings_dir,
        ticker="KGF.L",
        company_name="Kingfisher plc",
        max_bodies=5,
    )
    assert result["attempted"] == 1
    assert result["fetched"] == 1
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    assert saved["filings"][0]["has_body"] is True
    assert (filings_dir / "bodies" / f"{row_id}.txt").exists()


def test_filing_counts_toward_body_penetration_excludes_rathbones_form_83():
    """eng-20260923-02: RAT.L Form 8.3 stubs must not inflate low-penetration scoring."""
    from value_investor.research.filings import filing_counts_toward_body_penetration

    assert (
        filing_counts_toward_body_penetration(
            {
                "headline": "Form 8.3 - NextEnergy Solar Fund Limited",
                "url": "https://www.investegate.co.uk/announcement/gnw/rathbones-group--rat/form-8-3-nextenergy-solar-fund-limited/9737162",
                "has_body": False,
                "entity_type": "holding_disclosure",
            }
        )
        is False
    )
    assert (
        filing_counts_toward_body_penetration(
            {
                "headline": "Total Voting Rights",
                "url": "https://www.investegate.co.uk/announcement/rns/rathbones-group--rat/total-voting-rights/9750019",
                "has_body": True,
            }
        )
        is True
    )


def test_filing_lacks_material_body_excludes_trst_holding_in_company():
    """eng-20260923-09: TRST.L Holding(s) in Company stubs must not inflate IWB gaps."""
    from value_investor.research.filings import filing_lacks_material_body

    assert (
        filing_lacks_material_body(
            {
                "headline": "Holding(s) in Company",
                "url": "https://www.investegate.co.uk/announcement/rns/trustpilot-group--trst/holding-s-in-company/9760000",
                "has_body": False,
            }
        )
        is False
    )


def test_filing_lacks_material_body_excludes_barc_l_dealer_disclosure_noise():
    """eng-20261224-01: BARC.L igc-20261224-01 — Form 38.5 / Irish Takeover / compact Form8.5 stubs."""
    from value_investor.research.filings import (
        classify_filing_entity_type,
        filing_counts_toward_body_penetration,
        filing_lacks_material_body,
    )

    rows = [
        {
            "headline": "Irish Takeover Panel DCC ENERGY PLC",
            "url": "https://www.investegate.co.uk/announcement/rns/barclays--barc/irish-takeover-panel-dcc-energy-plc/9941507",
            "source": "investegate_direct",
            "period": "other",
            "has_body": False,
        },
        {
            "headline": "Form8.5(EPT/NON-RI) MELROSE INDUSTRIES PLC REPLACE",
            "url": "https://www.investegate.co.uk/announcement/rns/barclays--barc/form8-5-ept-non-ri-melrose-industries-plc-replace/9941101",
            "source": "investegate_direct",
            "period": "other",
            "has_body": False,
        },
        {
            "headline": "FORM 38.5(b) DCC ENERGY PLC",
            "url": "https://www.investegate.co.uk/announcement/rns/barclays--barc/form-38-5-b-dcc-energy-plc/9939083",
            "source": "investegate_direct",
            "period": "other",
            "has_body": False,
        },
        {
            "headline": "Completion of Buyback Programme",
            "url": "https://www.investegate.co.uk/announcement/rns/barclays--barc/completion-of-buyback-programme/9940793",
            "source": "investegate_direct",
            "period": "other",
            "has_body": False,
        },
    ]
    for row in rows:
        assert filing_lacks_material_body(row) is False
        assert filing_counts_toward_body_penetration(row) is False
    assert classify_filing_entity_type(rows[0]) == "holding_disclosure"
    assert classify_filing_entity_type(rows[1]) == "holding_disclosure"
    assert classify_filing_entity_type(rows[2]) == "holding_disclosure"


def test_filing_lacks_material_body_excludes_barc_l_investegate_form83_compact_slugs():
    """eng-20270101-02: BARC.L igc-20270101-01 — mangled Form8.3 Investegate major-holding stubs."""
    from value_investor.research.filings import (
        classify_filing_entity_type,
        filing_counts_toward_body_penetration,
        filing_lacks_material_body,
    )

    rows = [
        {
            "headline": "Form8.3SPROTTPHYSICALURANIUMTRUST(ACLOSED-ENDFUNDM",
            "url": "https://www.investegate.co.uk/announcement/rns/barclays--barc/form8-3sprottphysicaluraniumtrust-aclosed-endfundm/9949199",
            "source": "investegate_direct",
            "period": "other",
            "has_body": False,
        },
        {
            "headline": "Form8.3SPROTTPHYSICALURANIUMTRUST(ACLOSED-ENDFUNDM",
            "url": "https://www.investegate.co.uk/announcement/rns/barclays--barc/form8-3sprottphysicaluraniumtrust-aclosed-endfundm/9951498",
            "source": "investegate_direct",
            "period": "other",
            "has_body": False,
        },
    ]
    for row in rows:
        assert classify_filing_entity_type(row) == "holding_disclosure"
        assert filing_lacks_material_body(row) is False
        assert filing_counts_toward_body_penetration(row) is False


def test_filing_lacks_material_body_excludes_barc_l_investegate_compact_holding_slugs():
    """eng-20261230-04: BARC.L igc-20261230-01 — mangled Form8.5 / IrishForm38.5 Investegate headlines."""
    from value_investor.research.filings import (
        classify_filing_entity_type,
        filing_counts_toward_body_penetration,
        filing_lacks_material_body,
    )

    rows = [
        {
            "headline": "Form8.5EPT/NonRIRHIMAGNESITAN.V.ANDRHIMAGNESITAHOL",
            "url": "https://www.investegate.co.uk/announcement/rns/barclays--barc/form8-5ept-nonrirhimagnesitan-v-andrhimagnesitahol/9944644",
            "source": "investegate_direct",
            "period": "other",
            "has_body": False,
        },
        {
            "headline": "IrishForm38.5BIRISHRESIDENTIALPROPERTIESREITPLC",
            "url": "https://www.investegate.co.uk/announcement/rns/barclays--barc/irishform38-5birishresidentialpropertiesreitplc/9944630",
            "source": "investegate_direct",
            "period": "other",
            "has_body": False,
        },
    ]
    for row in rows:
        assert classify_filing_entity_type(row) == "holding_disclosure"
        assert filing_lacks_material_body(row) is False
        assert filing_counts_toward_body_penetration(row) is False


def test_filing_lacks_material_body_excludes_pinewood_holding_disclosures():
    """eng-20260923-01: PINE.L Form 8.3/8.5 and major-holding RNS are not IWB gaps."""
    from value_investor.research.filings import filing_lacks_material_body

    assert (
        filing_lacks_material_body(
            {
                "headline": "Form 8.3 - Pinewood Technologies Group plc",
                "url": "https://www.investegate.co.uk/announcement/rns/pinewood-technologies-group--pine/form-8-3-pinewood-technologies-group-plc/9763653",
                "has_body": False,
                "entity_type": "holding_disclosure",
            }
        )
        is False
    )
    assert (
        filing_lacks_material_body(
            {
                "headline": "Form 8.5 (EPT/NON-RI) Pinewood Technologies Group",
                "url": "https://www.investegate.co.uk/announcement/rns/pinewood-technologies-group--pine/form-8-5-ept-non-ri-pinewood-technologies-group/9763292",
                "has_body": False,
            }
        )
        is False
    )
    assert (
        filing_lacks_material_body(
            {
                "headline": "Standard form for notification of major holdings",
                "url": "https://www.investegate.co.uk/announcement/rns/pinewood-technologies-group--pine/standard-form-for-notification-of-major-holdings-/9761561",
                "has_body": False,
            }
        )
        is False
    )
    assert (
        filing_lacks_material_body(
            {
                "headline": "Update on Letter of Intent",
                "url": "https://www.investegate.co.uk/announcement/rns/pinewood-technologies-group--pine/update-on-letter-of-intent-/9761772",
                "has_body": False,
                "period": "other",
            }
        )
        is True
    )
    assert (
        filing_lacks_material_body(
            {
                "headline": "Half year results",
                "url": "http://www.rns-pdf.londonstockexchange.com/rns/8727D_1-2026-5-11.pdf",
                "has_body": False,
                "period": "interim",
            }
        )
        is True
    )
    assert (
        filing_lacks_material_body(
            {
                "headline": "Half year results",
                "url": "http://www.rns-pdf.londonstockexchange.com/rns/8727D_1-2026-5-11.pdf",
                "has_body": True,
            }
        )
        is False
    )


def test_refetch_ir_allowlist_filing_bodies_itv_l(tmp_path: Path, monkeypatch):
    allowlist_path = tmp_path / "empty_ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()

    rows = fetch_filings_ir_allowlist("ITV.L", path=allowlist_path)
    fy_url = next(row["url"] for row in rows if row["period"] == "annual" and "2025" in row["url"])
    import hashlib

    digest = hashlib.sha256(fy_url.encode("utf-8")).hexdigest()[:16]
    (filings_dir / "filings_index.json").write_text(
        json.dumps(
            {
                "filings": [
                    {
                        "id": f"ir_{digest}",
                        "source": "ir_allowlist",
                        "headline": "ITV FY2025 results presentation",
                        "url": fy_url,
                        "period": "annual",
                        "has_body": False,
                        "body_path": None,
                        "priority": 130,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    sample_body = (
        "ITV Studios segment revenue £2,130m for FY2025. Studios margin 13-15%. "
        "Dividend policy 5.0p per share. Pro-forma cash flow bridge." + ("x" * 220)
    )
    monkeypatch.setattr(
        "value_investor.research.filings.fetch_filing_body",
        lambda url: sample_body if url == fy_url else None,
    )
    monkeypatch.setattr(
        "value_investor.research.filings._fetch_ir_pdf_alternate_candidates",
        lambda _url: [],
    )
    monkeypatch.setattr(
        "value_investor.research.filings.fetch_filings_investegate_company",
        lambda **kwargs: [],
    )

    result = refetch_ir_allowlist_filing_bodies(
        filings_dir,
        "ITV.L",
        company_name="ITV plc",
        max_bodies=5,
        allowlist_path=allowlist_path,
    )
    assert result["fetched"] == 1
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    assert saved["filings"][0]["has_body"] is True
    body_text = (filings_dir / "bodies" / f"ir_{digest}.txt").read_text(encoding="utf-8")
    assert "Studios margin" in body_text
    assert "Dividend policy" in body_text


def test_fetch_ir_allowlist_body_rejects_short_pdf(monkeypatch):
    url = "https://www.hikma.com/media/1u2besjf/april-2026-trading-update-vfinal.pdf"
    row = {
        "id": "ir_a9733d0de6aec27d",
        "source": "ir_allowlist",
        "headline": "IR allowlist document — april-2026-trading-update-vfinal.pdf",
        "url": url,
        "period": "trading_update",
    }
    monkeypatch.setattr(
        "value_investor.research.filings.fetch_filing_body",
        lambda _url: "too short",
    )
    monkeypatch.setattr(
        "value_investor.research.filings.fetch_filings_investegate_company",
        lambda **kwargs: [],
    )

    body, source = _fetch_ir_allowlist_body(
        row,
        ticker="HIK.L",
        company_name="Hikma Pharmaceuticals PLC",
        investegate_cache=[],
    )
    assert body is None
    assert source is None


def test_fetch_ir_allowlist_body_investegate_fallback_hik_trading_update(monkeypatch):
    url = "https://www.hikma.com/media/1u2besjf/april-2026-trading-update-vfinal.pdf"
    investegate_url = (
        "https://www.investegate.co.uk/announcement/rns/hikma-pharmaceuticals--hik/"
        "trading-statement/9533700"
    )
    row = {
        "id": "ir_a9733d0de6aec27d",
        "source": "ir_allowlist",
        "headline": "IR allowlist document — april-2026-trading-update-vfinal.pdf",
        "url": url,
        "period": "trading_update",
    }
    investegate_rows = [
        {
            "source": "investegate_direct",
            "headline": "Trading Statement",
            "url": investegate_url,
            "period": "trading_update",
        }
    ]
    sample_html = (
        "Hikma reiterates full year 2026 guidance following encouraging start to the year. "
        "Group revenue to grow in the range of 2% to 4% and operating profit "
        "in the range of $720 million to $770 million. Dividend of 48 cents per share."
        + ("x" * 220)
    )

    monkeypatch.setattr(
        "value_investor.research.filings.fetch_filing_body",
        lambda _url: None,
    )
    monkeypatch.setattr(
        "value_investor.research.filings._fetch_investegate_html_body",
        lambda ig_url: sample_html if ig_url == investegate_url else None,
    )

    body, source = _fetch_ir_allowlist_body(
        row,
        ticker="HIK.L",
        company_name="Hikma Pharmaceuticals PLC",
        investegate_cache=investegate_rows,
    )
    assert source == "investegate_html"
    assert "720 million" in (body or "")
    assert _filing_text_is_substantive(body or "")


def test_validate_ir_allowlist_body_rejects_interim_for_trading_update():
    """April trading-update URL must not accept H1 interim HTML (HIK.L regression)."""
    url = "https://www.hikma.com/media/1u2besjf/april-2026-trading-update-vfinal.pdf"
    row = {
        "id": "ir_a9733d0de6aec27d",
        "source": "ir_allowlist",
        "headline": "IR allowlist document — april-2026-trading-update-vfinal.pdf",
        "url": url,
        "period": "trading_update",
    }
    interim_body = (
        "Hikma Pharmaceuticals PLC announces half year interim results for the six months "
        "ended 30 June 2025. Revenue increased 8% and interim dividend declared." + ("x" * 220)
    )
    valid, reason = _validate_ir_allowlist_body_content(row, interim_body)
    assert valid is False
    assert reason == "period_mismatch"

    trading_body = (
        "Hikma reiterates full year 2026 guidance following an encouraging start to the year. "
        "Trading update: group revenue to grow 2% to 4% and operating profit "
        "in the range of $720 million to $770 million." + ("x" * 220)
    )
    valid, reason = _validate_ir_allowlist_body_content(row, trading_body)
    assert valid is True
    assert reason is None


def test_fetch_ir_allowlist_body_rejects_mismatched_investegate_fallback(monkeypatch):
    """Investegate HTML that fails period validation must not be accepted."""
    url = "https://www.hikma.com/media/1u2besjf/april-2026-trading-update-vfinal.pdf"
    investegate_url = (
        "https://www.investegate.co.uk/announcement/rns/hikma-pharmaceuticals--hik/"
        "interim-results/9533700"
    )
    row = {
        "id": "ir_a9733d0de6aec27d",
        "source": "ir_allowlist",
        "headline": "IR allowlist document — april-2026-trading-update-vfinal.pdf",
        "url": url,
        "period": "trading_update",
    }
    interim_html = (
        "Hikma Pharmaceuticals PLC half year interim results for six months ended June 2025. "
        "Revenue up 8% with interim dividend of 17 cents per share." + ("x" * 220)
    )
    investegate_rows = [
        {
            "headline": "Trading Statement",
            "url": investegate_url,
            "period": "trading_update",
        }
    ]

    monkeypatch.setattr(
        "value_investor.research.filings.fetch_filing_body",
        lambda _url: None,
    )
    monkeypatch.setattr(
        "value_investor.research.filings._fetch_ir_pdf_alternate_candidates",
        lambda _url: [],
    )
    monkeypatch.setattr(
        "value_investor.research.filings._fetch_investegate_html_body",
        lambda ig_url: interim_html if ig_url == investegate_url else None,
    )

    body, source = _fetch_ir_allowlist_body(
        row,
        ticker="HIK.L",
        company_name="Hikma Pharmaceuticals PLC",
        investegate_cache=investegate_rows,
    )
    assert body is None
    assert source is None


def test_fetch_ir_allowlist_body_alternate_pdf_parser_on_mismatch(monkeypatch):
    """When pypdf text fails validation, retry with alternate parser output."""
    url = "https://www.hikma.com/media/1u2besjf/april-2026-trading-update-vfinal.pdf"
    row = {
        "id": "ir_a9733d0de6aec27d",
        "source": "ir_allowlist",
        "headline": "IR allowlist document — april-2026-trading-update-vfinal.pdf",
        "url": url,
        "period": "trading_update",
    }
    bad_pdf = (
        "Hikma Pharmaceuticals PLC half year interim results for six months ended June 2025."
        + ("x" * 220)
    )
    good_pdf = (
        "Hikma trading update April 2026: group revenue growth 2% to 4% and operating profit "
        "guidance $720 million to $770 million." + ("x" * 220)
    )

    monkeypatch.setattr(
        "value_investor.research.filings.fetch_filing_body",
        lambda _url: bad_pdf,
    )
    monkeypatch.setattr(
        "value_investor.research.filings._fetch_ir_pdf_alternate_candidates",
        lambda _url: [(good_pdf, "pymupdf")],
    )
    monkeypatch.setattr(
        "value_investor.research.filings.fetch_filings_investegate_company",
        lambda **kwargs: [],
    )

    body, source = _fetch_ir_allowlist_body(
        row,
        ticker="HIK.L",
        company_name="Hikma Pharmaceuticals PLC",
    )
    assert source == "pdf_pymupdf"
    assert "trading update" in (body or "").lower()


def test_refetch_ir_allowlist_filing_bodies_stores_content_hash(tmp_path: Path, monkeypatch):
    allowlist_path = tmp_path / "ir_urls.json"
    url = "https://example.com/april-2026-trading-update-vfinal.pdf"
    allowlist_path.write_text(json.dumps({"urls": {"CUSTOM.L": [url]}}), encoding="utf-8")
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    digest = "269391cd9a247a83"
    (filings_dir / "filings_index.json").write_text(
        json.dumps(
            {
                "filings": [
                    {
                        "id": f"ir_{digest}",
                        "source": "ir_allowlist",
                        "headline": "IR allowlist document — april-2026-trading-update-vfinal.pdf",
                        "url": url,
                        "period": "trading_update",
                        "has_body": False,
                        "body_path": None,
                        "priority": 130,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    sample_body = (
        "Trading update April 2026: revenue growth 2% to 4% and operating profit "
        "in the range of $720 million." + ("x" * 220)
    )

    monkeypatch.setattr(
        "value_investor.research.filings.fetch_filing_body",
        lambda _url: sample_body,
    )
    monkeypatch.setattr(
        "value_investor.research.filings._fetch_ir_pdf_alternate_candidates",
        lambda _url: [],
    )
    monkeypatch.setattr(
        "value_investor.research.filings.fetch_filings_investegate_company",
        lambda **kwargs: [],
    )

    result = refetch_ir_allowlist_filing_bodies(
        filings_dir,
        "CUSTOM.L",
        max_bodies=5,
        allowlist_path=allowlist_path,
    )
    assert result["fetched"] == 1
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    row = saved["filings"][0]
    assert row["has_body"] is True
    assert row["body_content_hash"] == _ir_body_content_hash(sample_body)


def test_match_ir_row_to_investegate_prefers_period_and_tokens():
    row = {
        "url": "https://www.hikma.com/media/1u2besjf/april-2026-trading-update-vfinal.pdf",
        "headline": "IR allowlist document — april-2026-trading-update-vfinal.pdf",
        "period": "trading_update",
    }
    candidates = [
        {
            "headline": "Full Year Results 2025",
            "url": "https://www.investegate.co.uk/announcement/rns/hik/fy/1",
            "period": "annual",
        },
        {
            "headline": "Trading Statement",
            "url": "https://www.investegate.co.uk/announcement/rns/hik/trading/1",
            "period": "trading_update",
        },
    ]
    matched = _match_ir_row_to_investegate(row, candidates)
    assert matched is not None
    assert matched["headline"] == "Trading Statement"


def test_refetch_ir_allowlist_filing_bodies_investegate_fallback(tmp_path: Path, monkeypatch):
    allowlist_path = tmp_path / "ir_urls.json"
    url = "https://example.com/april-2026-trading-update-vfinal.pdf"
    allowlist_path.write_text(json.dumps({"urls": {"CUSTOM.L": [url]}}), encoding="utf-8")
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    digest = "269391cd9a247a83"
    (filings_dir / "filings_index.json").write_text(
        json.dumps(
            {
                "filings": [
                    {
                        "id": f"ir_{digest}",
                        "source": "ir_allowlist",
                        "headline": "IR allowlist document — april-2026-trading-update-vfinal.pdf",
                        "url": url,
                        "period": "trading_update",
                        "has_body": False,
                        "body_path": None,
                        "priority": 130,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    investegate_url = (
        "https://www.investegate.co.uk/announcement/rns/custom-co--cus/trading-statement/9533700"
    )
    fallback_body = (
        "Trading update April 2026: Hikma reiterates full year 2026 guidance. "
        "Revenue growth 2% to 4%. Operating profit $720 million to $770 million." + ("x" * 220)
    )

    monkeypatch.setattr(
        "value_investor.research.filings.fetch_filing_body",
        lambda _url: None,
    )
    monkeypatch.setattr(
        "value_investor.research.filings._fetch_ir_pdf_alternate_candidates",
        lambda _url: [],
    )
    monkeypatch.setattr(
        "value_investor.research.filings.fetch_filings_investegate_company",
        lambda **kwargs: [
            {
                "headline": "Trading Statement",
                "url": investegate_url,
                "period": "trading_update",
            }
        ],
    )
    monkeypatch.setattr(
        "value_investor.research.filings._fetch_investegate_html_body",
        lambda ig_url: fallback_body if ig_url == investegate_url else None,
    )

    result = refetch_ir_allowlist_filing_bodies(
        filings_dir,
        "CUSTOM.L",
        company_name="Custom Co PLC",
        max_bodies=5,
        allowlist_path=allowlist_path,
    )
    assert result["fetched"] == 1
    assert result["investegate_fallbacks"] == 1
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    assert saved["filings"][0]["has_body"] is True
    assert (filings_dir / "bodies" / f"ir_{digest}.txt").exists()


def test_fetch_filings_ir_allowlist_hik_l_builtin(tmp_path: Path):
    """HIK.L trading-update and results PDFs ship in the built-in IR allowlist."""
    allowlist_path = tmp_path / "empty_ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("HIK.L", path=allowlist_path)
    urls = {row["url"] for row in rows}
    assert any("april-2026-trading-update-vfinal.pdf" in url for url in urls)
    assert any("annual-report" in url for url in urls)
    assert all(row["source"] == "ir_allowlist" for row in rows)


def test_fetch_filings_ir_allowlist_trst_l_builtin(tmp_path: Path):
    """eng-20260923-09: TRST.L statutory FY/H1 PDFs ship in the built-in IR allowlist."""
    allowlist_path = tmp_path / "empty_ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("TRST.L", path=allowlist_path)
    urls = {row["url"] for row in rows}
    assert len(rows) >= 5
    assert any("Trustpilot_Annual_Report_2025_FINAL.pdf" in url for url in urls)
    assert any("FY_2025_-_Prelims_FINAL.pdf" in url for url in urls)
    assert any("H1-26_Results_FINAL.pdf" in url for url in urls)
    assert any(row["period"] == "annual" for row in rows)
    assert any(row["period"] == "interim" for row in rows)
    assert any("FY25_Trading_Update" in url for url in urls)
    assert all(row["source"] == "ir_allowlist" for row in rows)


def test_refetch_ir_allowlist_trst_l_prelims_pdf(tmp_path: Path, monkeypatch):
    """eng-20260923-09: TRST FY25 prelims allowlist PDF extracts a substantive body."""
    allowlist_path = tmp_path / "empty_ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    rows = fetch_filings_ir_allowlist("TRST.L", path=allowlist_path)
    prelims = next(row for row in rows if "Prelims_FINAL" in row["url"])
    prelims_body = (
        "Trustpilot Group plc Strong FY25 results supported by AI growth.\n"
        "Bookings $291.4m up 18% at constant currency. Adjusted EBITDA $40.7m margin 15.6%.\n"
        "Operating cash flow $59.2m. Adjusted free cash flow $46.6m.\n" + ("detail " * 80)
    )

    monkeypatch.setattr(
        "value_investor.research.filings.fetch_filing_body",
        lambda url: prelims_body if url == prelims["url"] else None,
    )
    monkeypatch.setattr(
        "value_investor.research.filings._fetch_ir_pdf_alternate_candidates",
        lambda _url: [],
    )

    result = refetch_ir_allowlist_filing_bodies(
        filings_dir,
        "TRST.L",
        company_name="Trustpilot Group plc",
        max_bodies=5,
        allowlist_path=allowlist_path,
    )
    assert result["fetched"] >= 1
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    bodied = [row for row in saved["filings"] if row.get("has_body")]
    assert any("Prelims_FINAL" in row.get("url", "") for row in bodied)


def test_fetch_filings_ir_allowlist_ebo_ax_builtin(tmp_path: Path):
    """EBO.AX annual/interim PDFs ship in the built-in IR allowlist (Markit + ASX)."""
    allowlist_path = tmp_path / "empty_ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("EBO.AX", path=allowlist_path)
    urls = {row["url"] for row in rows}
    assert any("2924-02984095-2A1616605" in url for url in urls)
    assert any("06nczkd8fndm9c.pdf" in url for url in urls)
    assert len(rows) >= 4
    assert all(row["source"] == "ir_allowlist" for row in rows)


def test_fetch_filings_ir_allowlist_gib_a_to_builtin(tmp_path: Path):
    """GIB-A.TO unmeasured leftover: SEC 40-F / 6-K HTML seeds the allowlist."""
    allowlist_path = tmp_path / "empty_ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("GIB-A.TO", path=allowlist_path)
    urls = {row["url"] for row in rows}
    assert len(rows) >= 4
    assert any("d88305d40f.htm" in url for url in urls)
    assert any("cgi-fy26_q3xpressrelease.htm" in url for url in urls)
    assert any(row["period"] == "annual" for row in rows)
    assert all(row["source"] == "ir_allowlist" for row in rows)
    assert fetch_filings_ir_allowlist("GIB-A", path=allowlist_path)


def test_fetch_filings_ir_allowlist_asx200_unmeasured_builtin(tmp_path: Path):
    """CDA/BSL/PXA buy-tier IR PDFs ship in the built-in allowlist."""
    allowlist_path = tmp_path / "empty_ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    cda = fetch_filings_ir_allowlist("CDA.AX", path=allowlist_path)
    assert len(cda) >= 4
    assert any("Codan-Limited_Annual-Report_2025.pdf" in row["url"] for row in cda)
    assert any("H1-FY26" in row["url"] for row in cda)

    bsl = fetch_filings_ir_allowlist("BSL.AX", path=allowlist_path)
    assert len(bsl) >= 4
    assert any(
        "FY2026_BlueScope_Full_Year_Results_Investor_Presentation.pdf" in row["url"] for row in bsl
    )

    pxa = fetch_filings_ir_allowlist("PXA.AX", path=allowlist_path)
    assert len(pxa) >= 4
    assert any("Appendix-4D-and-half-year-report-FY26" in row["url"] for row in pxa)
    assert any(row["period"] == "annual" for row in pxa)
    assert all(row["source"] == "ir_allowlist" for row in cda + bsl + pxa)


def test_fetch_filings_ir_allowlist_yal_ax_asx200_iwb_builtin(tmp_path: Path):
    """eng-20261004-07: YAL.AX leftover IWB — seed Markit/ASX statutory PDFs (not Market Index HTML)."""
    allowlist_path = tmp_path / "empty_ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("YAL.AX", path=allowlist_path)
    urls = {row["url"] for row in rows}
    assert len(rows) == 3
    assert any("06frjf61kmrm39.pdf" in url for url in urls)
    assert any("2A1698934" in url for url in urls)
    assert any("2A1700926" in url for url in urls)
    assert all(row["source"] == "ir_allowlist" for row in rows)
    assert "YAL.AX" not in PARKED_SOURCE_HUNTER_SKIP


def test_parked_source_hunter_yal_ax_asx200_has_fetchable_ir():
    """eng-20261004-07: YAL.AX leftover IWB — Markit/ASX statutory PDFs in _BUILTIN_IR_URLS."""
    assert "YAL.AX" not in PARKED_SOURCE_HUNTER_SKIP
    urls = _BUILTIN_IR_URLS.get("YAL.AX") or []
    assert len(urls) == 3
    assert any("06frjf61kmrm39.pdf" in url for url in urls)
    assert any("2A1698934" in url for url in urls)
    assert any("2A1700926" in url for url in urls)


def test_yal_ax_markit_leftover_pdfs_live_fetch():
    """eng-20261004-07: Markit PDFs for parked IWB documentKeys fetch substantive bodies."""
    interim = "https://asx.api.markitdigital.com/asx-research/1.0/file/2924-03139235-2A1698934"
    kestrel = "https://asx.api.markitdigital.com/asx-research/1.0/file/2924-03142935-2A1700926"
    for url in (interim, kestrel):
        body = fetch_filing_body(url)
        assert body and len(body) > 1000
        assert "YANCOAL" in body.upper() or "Yancoal" in body


def test_fetch_filings_ir_allowlist_fmg_ax_asx200_iwb_builtin(tmp_path: Path):
    """eng-20261009-02: FMG.AX leftover IWB — seed Markit/ASX PDFs for unfetchable Market Index rows."""
    allowlist_path = tmp_path / "empty_ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("FMG.AX", path=allowlist_path)
    urls = {row["url"] for row in rows}
    assert len(rows) == 3
    assert any("6A1315517" in url for url in urls)
    assert any("6A1339357" in url for url in urls)
    assert any("06q63y7tn13n1k.pdf" in url for url in urls)
    assert all(row["source"] == "ir_allowlist" for row in rows)
    assert "FMG.AX" not in PARKED_SOURCE_HUNTER_SKIP


def test_fetch_filings_ir_allowlist_nem_ax_asx200_builtin(tmp_path: Path):
    """eng-20261103-05: NEM.AX buy-tier no_key_bodies — seed SEC FY2025 Form 10-K HTML."""
    allowlist_path = tmp_path / "empty_ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("NEM.AX", path=allowlist_path)
    assert len(rows) == 1
    assert rows[0]["period"] == "annual"
    assert "nem-20251231.htm" in rows[0]["url"]
    assert all(row["source"] == "ir_allowlist" for row in rows)
    assert "NEM.AX" not in PARKED_SOURCE_HUNTER_SKIP
    assert len(fetch_filings_ir_allowlist("NEM", path=allowlist_path)) == 1


def test_parked_source_hunter_nem_ax_asx200_has_fetchable_ir():
    """eng-20261103-05: NEM.AX leftover — SEC FY2025 10-K primary HTML in _BUILTIN_IR_URLS."""
    assert "NEM.AX" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("NEM.AX")
    assert len(rows) == 1
    assert rows[0]["period"] == "annual"
    url = rows[0]["url"]
    assert "sec.gov" in url
    body = _live_fetch_filing_body(url)
    assert len(body) >= 50000
    assert "newmont" in body.lower()


def test_fetch_filings_ir_allowlist_alk_ax_asx200_iwb_builtin(tmp_path: Path):
    """eng-20261106-02: ALK.AX leftover IWB — seed investors.alkane.com.au statutory/ASX PDFs."""
    allowlist_path = tmp_path / "empty_ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("ALK.AX", path=allowlist_path)
    urls = {row["url"] for row in rows}
    assert len(rows) == 3
    assert any("Annual-Report-to-shareholders.pdf" in url for url in urls)
    assert any("March-Quarterly-Activities-Report.pdf" in url for url in urls)
    assert any("Diggers-amp-Dealers-Mining-Forum-Presentation.pdf" in url for url in urls)
    assert all(row["source"] == "ir_allowlist" for row in rows)
    assert "ALK.AX" not in PARKED_SOURCE_HUNTER_SKIP


def test_parked_source_hunter_alk_ax_asx200_has_fetchable_ir():
    """eng-20261106-02: ALK.AX IWB — Alkane IR PDFs in _BUILTIN_IR_URLS live-fetch with issuer text."""
    assert "ALK.AX" not in PARKED_SOURCE_HUNTER_SKIP
    urls = _BUILTIN_IR_URLS.get("ALK.AX") or []
    assert len(urls) == 3
    annual = next(url for url in urls if "Annual-Report-to-shareholders.pdf" in url)
    body = _live_fetch_filing_body(annual)
    assert len(body) >= 10000
    assert "alkane" in body.lower()


def test_fetch_filings_ir_allowlist_imd_ax_asx200_builtin(tmp_path: Path):
    """eng-20261109-01: IMD.AX buy-tier no_key_bodies — seed imdex.com FY26 annual + Weblink 1H26 4D."""
    allowlist_path = tmp_path / "empty_ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("IMD.AX", path=allowlist_path)
    periods = {row["period"] for row in rows}
    urls = {row["url"] for row in rows}
    assert len(rows) == 2
    assert periods == {"annual", "interim"}
    assert any("30-FY26-Imdex-Annual-Report.pdf" in url for url in urls)
    assert any("wcsecure.weblink.com.au/pdf/IMD/03059253.pdf" in url for url in urls)
    assert all(row["source"] == "ir_allowlist" for row in rows)
    assert "IMD.AX" not in PARKED_SOURCE_HUNTER_SKIP


def test_fetch_filings_ir_allowlist_nhc_ax_asx200_builtin(tmp_path: Path):
    """eng-20261115-02: NHC.AX buy-tier no_key_bodies — seed FY26 Appendix 4E + 1H26 4D statutory PDFs."""
    allowlist_path = tmp_path / "empty_ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("NHC.AX", path=allowlist_path)
    periods = {row["period"] for row in rows}
    urls = {row["url"] for row in rows}
    assert len(rows) == 2
    assert periods == {"annual", "interim"}
    assert any("07434xc906mx0p.pdf" in url for url in urls)
    assert any("Appendix-4D-and-Half-Year-Financial-Report-2026.pdf" in url for url in urls)
    assert all(row["source"] == "ir_allowlist" for row in rows)
    assert "NHC.AX" not in PARKED_SOURCE_HUNTER_SKIP


def test_fetch_filings_ir_allowlist_hvn_ax_asx200_builtin(tmp_path: Path):
    """eng-20261117-02: HVN.AX buy-tier no_key_bodies — seed FY26 / 1H26 Markit results presentations."""
    allowlist_path = tmp_path / "empty_ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("HVN.AX", path=allowlist_path)
    periods = {row["period"] for row in rows}
    urls = {row["url"] for row in rows}
    assert len(rows) == 2
    assert periods == {"annual", "interim"}
    assert any("2A1693078" in url for url in urls)
    assert any("2A1656711" in url for url in urls)
    assert all(row["source"] == "ir_allowlist" for row in rows)
    assert "HVN.AX" not in PARKED_SOURCE_HUNTER_SKIP


def test_fetch_filings_ir_allowlist_cne_l_ftse_smallcap_builtin(tmp_path: Path):
    """eng-20261117-03: CNE.L buy-tier no_key_bodies — capricornenergy.com FY AR + H1 interim PDFs."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("CNE.L", path=allowlist_path)
    assert len(rows) == 3
    assert all(row["source"] == "ir_allowlist" for row in rows)
    periods = {row["period"] for row in rows}
    assert periods == {"annual", "interim"}
    assert sum(1 for row in rows if row["period"] == "annual") == 2
    assert sum(1 for row in rows if row["period"] == "interim") == 1
    urls = [row["url"] for row in rows]
    assert any("capricorn_ar25_final.pdf" in url for url in urls)
    assert any("capricorn-energy-ar-2024.pdf" in url for url in urls)
    assert any("interim-results-2026.pdf" in url for url in urls)
    assert all("capricornenergy.com" in url for url in urls)
    assert "CNE.L" not in PARKED_SOURCE_HUNTER_SKIP


def test_parked_source_hunter_cne_l_ftse_smallcap_has_fetchable_ir():
    """eng-20261117-03: CNE.L leftover — capricornenergy.com statutory PDFs live-fetch with issuer text."""
    assert "CNE.L" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("CNE.L")
    assert len(rows) == 3
    urls = [row["url"] for row in rows]
    assert all("capricornenergy.com" in url for url in urls)
    assert any("capricorn_ar25_final.pdf" in url for url in urls)
    _first_fetchable_allowlist_body(urls)


def test_fetch_filings_ir_allowlist_ftse350_bnzl_l_builtins(tmp_path: Path):
    """eng-20261210-05: BNZL.L buy-tier no_key_bodies — bunzl.com / FCA NSM statutory annual pack."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("BNZL.L", path=allowlist_path)
    assert len(rows) == 2
    assert all(row["source"] == "ir_allowlist" for row in rows)
    assert all(row["period"] == "annual" for row in rows)
    urls = [row["url"] for row in rows]
    assert any("financial-statements-2025.pdf" in url for url in urls)
    assert any("213800Q1Q9DV4L78UM09-2025-12-31-T01.xhtml" in url for url in urls)


def test_fetch_filings_ir_allowlist_ftse_smallcap_lsl_l_builtins(tmp_path: Path):
    """eng-20261120-02: LSL.L buy-tier no_key_bodies — lslps.co.uk FY2025/2024 statutory AR PDFs."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("LSL.L", path=allowlist_path)
    assert len(rows) == 2
    assert all(row["source"] == "ir_allowlist" for row in rows)
    assert all(row["period"] == "annual" for row in rows)
    urls = [row["url"] for row in rows]
    assert any("Annual%20Report%202025.pdf" in url for url in urls)
    assert any("Annual%20report%202024.pdf" in url for url in urls)
    assert all("lslps.co.uk/uploads/media_file" in url for url in urls)
    assert "LSL.L" not in PARKED_SOURCE_HUNTER_SKIP


def test_parked_source_hunter_lsl_l_ftse_smallcap_has_fetchable_ir():
    """eng-20261120-02: LSL.L has live lslps.co.uk FY2025/2024 annual report statutory PDFs."""
    assert "LSL.L" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("LSL.L")
    assert len(rows) == 2
    urls = [row["url"] for row in rows]
    assert all("lslps.co.uk" in url for url in urls)
    assert any("Annual%20Report%202025.pdf" in url for url in urls)
    _first_fetchable_allowlist_body(urls)


def test_parked_source_hunter_hvn_ax_asx200_has_fetchable_ir():
    """eng-20261117-02: HVN.AX leftover — Markit FY26 / 1H26 presentation PDFs live-fetch with issuer text."""
    from value_investor.research.filings import _ESEF_ENTITY_SEARCH_ALIASES

    assert "HVN.AX" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("HVN.AX")
    assert len(rows) == 2
    annual = next(row for row in rows if row["period"] == "annual")
    interim = next(row for row in rows if row["period"] == "interim")
    aliases = _ESEF_ENTITY_SEARCH_ALIASES.get("HVN") or ()
    assert any("Harvey Norman" in a for a in aliases)
    annual_body = _live_fetch_filing_body(annual["url"])
    assert len(annual_body) >= 10000
    assert "harvey norman" in annual_body.lower()
    interim_body = _live_fetch_filing_body(interim["url"])
    assert len(interim_body) >= 10000
    assert "harvey norman" in interim_body.lower()


def test_parked_source_hunter_nhc_ax_asx200_has_fetchable_ir():
    """eng-20261115-02: NHC.AX leftover — ASX / newhopegroup statutory PDFs live-fetch with issuer text."""
    from value_investor.research.filings import _ESEF_ENTITY_SEARCH_ALIASES

    assert "NHC.AX" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("NHC.AX")
    assert len(rows) == 2
    annual = next(row for row in rows if row["period"] == "annual")
    interim = next(row for row in rows if row["period"] == "interim")
    aliases = _ESEF_ENTITY_SEARCH_ALIASES.get("NHC") or ()
    assert any("New Hope" in a for a in aliases)
    annual_body = _live_fetch_filing_body(annual["url"])
    assert len(annual_body) >= 50000
    assert "new hope" in annual_body.lower()
    interim_body = _live_fetch_filing_body(interim["url"])
    assert len(interim_body) >= 50000
    assert "appendix 4d" in interim_body.lower()
    assert "new hope" in interim_body.lower()


def test_parked_source_hunter_imd_ax_asx200_has_fetchable_ir():
    """eng-20261109-01: IMD.AX leftover — imdex.com / Weblink statutory PDFs live-fetch with issuer text."""
    assert "IMD.AX" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("IMD.AX")
    assert len(rows) == 2
    annual = next(row for row in rows if row["period"] == "annual")
    interim = next(row for row in rows if row["period"] == "interim")
    annual_body = _live_fetch_filing_body(annual["url"])
    assert len(annual_body) >= 50000
    assert "imdex" in annual_body.lower()
    interim_body = _live_fetch_filing_body(interim["url"])
    assert len(interim_body) >= 10000
    assert "appendix 4d" in interim_body.lower() or "half-year" in interim_body.lower()
    assert "imdex" in interim_body.lower()


def test_fetch_filings_ir_allowlist_paf_l_aim_builtin(tmp_path: Path):
    """eng-20261104-01: AIM PAF.L unfetchable_iwb — FY2026 integrated annual report."""
    allowlist_path = tmp_path / "empty_ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("PAF.L", path=allowlist_path)
    assert len(rows) == 1
    assert rows[0]["source"] == "ir_allowlist"
    assert rows[0]["period"] == "annual"
    assert rows[0]["url"].endswith("Pan-African-Resources-integrated-annual-report-2026.pdf")
    assert "panafricanresources.com" in rows[0]["url"]
    assert "PAF.L" not in PARKED_SOURCE_HUNTER_SKIP


def test_paf_l_ir_fetch_sends_financial_reports_referer(monkeypatch):
    """eng-20261104-01: bare GET is Cloudflare 403; the IR page Referer returns the PDF."""
    url = (
        "https://www.panafricanresources.com/wp-content/uploads/2026/09/"
        "Pan-African-Resources-integrated-annual-report-2026.pdf"
    )
    captured: dict[str, str] = {}

    class _Resp:
        headers: dict[str, str] = {}

        def read(self) -> bytes:
            return b"%PDF-1.4\n"

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    def _urlopen(request, timeout=30):
        captured["referer"] = request.get_header("Referer") or ""
        captured["url"] = request.full_url
        return _Resp()

    monkeypatch.setattr("urllib.request.urlopen", _urlopen)
    fetch_filing_body(url)
    assert captured["url"] == url
    assert captured["referer"] == (
        "https://www.panafricanresources.com/investors/financial-reports/"
    )


def test_parked_source_hunter_paf_l_aim_has_fetchable_ir():
    """eng-20261104-01: PAF.L FY2026 integrated annual report live-fetches with the IR Referer."""
    assert "PAF.L" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("PAF.L")
    assert len(rows) == 1
    assert rows[0]["period"] == "annual"
    body = _live_fetch_filing_body(rows[0]["url"])
    assert len(body) >= 5000
    assert "pan african" in body.lower()
    valid, reason = _validate_ir_allowlist_body_content(rows[0], body, ticker="PAF.L")
    assert valid, reason


def test_fetch_filings_ir_allowlist_asy_l_aim_builtin(tmp_path: Path):
    """eng-20261214-01: AIM ASY.L unfetchable_iwb — FY2023–2025 statutory annual report PDFs."""
    allowlist_path = tmp_path / "empty_ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("ASY.L", path=allowlist_path)
    assert len(rows) == 3
    assert all(row["source"] == "ir_allowlist" for row in rows)
    assert all(row["period"] == "annual" for row in rows)
    urls = [row["url"] for row in rows]
    assert any("ASG-annual-report-2025.pdf" in url for url in urls)
    assert any("ASG-annual-report-2024.pdf" in url for url in urls)
    assert any("AR2023-indexed-linked.pdf" in url for url in urls)
    assert "ASY.L" not in PARKED_SOURCE_HUNTER_SKIP


def test_parked_source_hunter_asy_l_aim_has_fetchable_ir():
    """eng-20261214-01: ASY.L FY2025 statutory annual report PDF live-fetches from wp-content."""
    assert "ASY.L" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("ASY.L")
    assert len(rows) == 3
    fy25 = next(row for row in rows if "ASG-annual-report-2025.pdf" in row["url"])
    assert fy25["period"] == "annual"
    body = _live_fetch_filing_body(fy25["url"])
    assert len(body) >= 5000
    assert "andrews sykes" in body.lower()
    valid, reason = _validate_ir_allowlist_body_content(fy25, body, ticker="ASY.L")
    assert valid, reason


def test_fetch_filings_ir_allowlist_smr_ax_asx200_builtin(tmp_path: Path):
    """eng-20261103-09: SMR.AX unfetchable_iwb — 1H26 half-year report / Appendix 4D."""
    allowlist_path = tmp_path / "empty_ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("SMR.AX", path=allowlist_path)
    assert len(rows) == 1
    assert rows[0]["source"] == "ir_allowlist"
    assert rows[0]["period"] == "interim"
    assert "6.-Website-Report.pdf" in rows[0]["url"]
    assert "stanmore.au" in rows[0]["url"]
    assert _IR_ALLOWLIST_URL_PERIOD[rows[0]["url"]] == "interim"
    assert "SMR.AX" not in PARKED_SOURCE_HUNTER_SKIP


def test_parked_source_hunter_smr_ax_asx200_has_fetchable_ir():
    """eng-20261103-09: SMR.AX 1H26 Appendix 4D live-fetches; do not bind the 2025 annual."""
    from value_investor.research.filings import _ESEF_ENTITY_SEARCH_ALIASES

    assert "SMR.AX" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("SMR.AX")
    assert len(rows) == 1
    assert rows[0]["period"] == "interim"
    assert "2025" not in rows[0]["url"]
    aliases = _ESEF_ENTITY_SEARCH_ALIASES.get("SMR") or ()
    assert any("Stanmore" in alias for alias in aliases)
    body = _live_fetch_filing_body(rows[0]["url"])
    assert len(body) >= 5000
    assert "stanmore" in body.lower()
    assert (
        "appendix 4d" in body.lower() or "half-year" in body.lower() or "half year" in body.lower()
    )
    valid, reason = _validate_ir_allowlist_body_content(rows[0], body, ticker="SMR.AX")
    assert valid, reason


def test_parked_source_hunter_fmg_ax_asx200_has_fetchable_ir():
    """eng-20261009-02: FMG.AX leftover IWB — Markit/ASX PDFs in _BUILTIN_IR_URLS."""
    from value_investor.research.filings import _ESEF_ENTITY_SEARCH_ALIASES

    assert "FMG.AX" not in PARKED_SOURCE_HUNTER_SKIP
    urls = _BUILTIN_IR_URLS.get("FMG.AX") or []
    assert len(urls) == 3
    assert any("6A1315517" in url for url in urls)
    assert any("6A1339357" in url for url in urls)
    assert any("06q63y7tn13n1k.pdf" in url for url in urls)
    # Opaque Markit documentKeys need issuer aliases for live-fetch title match.
    aliases = _ESEF_ENTITY_SEARCH_ALIASES.get("FMG") or ()
    assert any("Fortescue" in a for a in aliases)


def test_fmg_ax_markit_leftover_pdfs_live_fetch():
    """eng-20261009-02: Markit/ASX PDFs for parked IWB documentKeys fetch substantive bodies."""
    acquisition = "https://asx.api.markitdigital.com/asx-research/1.0/file/2924-03066248-6A1315517"
    dividend = "https://asx.api.markitdigital.com/asx-research/1.0/file/2924-03123284-6A1339357"
    debt = "https://announcements.asx.com.au/asxpdf/20251007/pdf/06q63y7tn13n1k.pdf"
    for url in (acquisition, dividend, debt):
        body, source = _fetch_ir_allowlist_body(
            {
                "id": "hunter_gate",
                "url": url,
                "period": _ir_allowlist_period_from_url(url),
                "source": "ir_allowlist",
            },
            ticker="FMG.AX",
        )
        assert body and len(body) >= 200, f"{url} source={source}"
        assert "FORTESCUE" in body.upper()


def test_resolve_asx_publisher_document_url_fmg_marketindex_iwb_inline():
    """eng-20261009-02: Market Index HTML shells map to data-api inline PDFs for FMG IWB rows."""
    from value_investor.research.filings import resolve_asx_publisher_document_url

    landing = (
        "https://www.marketindex.com.au/asx/fmg/announcements/dividenddistribution-fmg-6A1339357"
    )
    resolved = resolve_asx_publisher_document_url(landing)
    assert resolved
    assert "data-api/api/v1/announcements/XASX:FMG:6A1339357/pdf/inline/" in resolved
    body = fetch_filing_body(landing)
    assert body and len(body) > 1000
    assert "FORTESCUE" in body.upper()


def test_fetch_filings_ir_allowlist_jbh_dnl_thin_builtin(tmp_path: Path):
    """JBH.AX / DNL.AX thin buy-tier: seed statutory PDFs when Markit latest-five is noise."""
    allowlist_path = tmp_path / "empty_ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    jbh = fetch_filings_ir_allowlist("JBH.AX", path=allowlist_path)
    assert len(jbh) >= 2
    assert any("072tbcc9lp0x8b.pdf" in row["url"] for row in jbh)
    assert any("2026_Full_Year_Results.pdf" in row["url"] for row in jbh)
    assert any(row["period"] == "annual" for row in jbh)

    dnl = fetch_filings_ir_allowlist("DNL.AX", path=allowlist_path)
    assert len(dnl) >= 3
    assert any("220734.pdf" in row["url"] for row in dnl)
    assert any("06jmnm30pch1kv.pdf" in row["url"] for row in dnl)
    assert any("291611.pdf" in row["url"] for row in dnl)
    assert not any("06zg0w0pw5rswl.pdf" in row["url"] for row in dnl)
    by_url = {row["url"]: row["period"] for row in dnl}
    annual_url = next(url for url in by_url if "220734.pdf" in url)
    hy_url = next(url for url in by_url if "291611.pdf" in url)
    assert by_url[annual_url] == "annual"
    assert by_url[hy_url] == "interim"
    assert all(row["source"] == "ir_allowlist" for row in jbh + dnl)


def test_load_ir_url_allowlist_canonicalizes_dnl_ax_dead_asx_guidance_url(tmp_path: Path):
    """ASX 1H26 guidance hash PDF maps to the investorpa half-year financial report."""
    dead = "https://announcements.asx.com.au/asxpdf/20260511/pdf/06zg0w0pw5rswl.pdf"
    live = "https://investorpa.com/announcement-pdf/20260511/291611.pdf"
    path = tmp_path / "ir.json"
    path.write_text(json.dumps({"urls": {"DNL.AX": [dead]}}), encoding="utf-8")
    mapping = load_ir_url_allowlist(path)
    assert live in mapping["DNL.AX"]
    assert dead not in mapping["DNL.AX"]
    assert _ir_allowlist_period_from_url(live) == "interim"


def test_load_ir_url_allowlist_canonicalizes_adyen_as_dead_h1_2025_frontify_url(tmp_path: Path):
    """eng-20261002-02: Rotated H1 2025 Frontify slug maps to live H1 2026 letter PDF."""
    dead = (
        "https://brand.adyen.com/api/asset/eyJjbGllbnRJZCI6bnVsbCwiaWQiOjgyOTA3LCJ0aW1lc3RhbXAiOjE3NTU3NjI1ODEs"
        "InZlcnNpb24iOjE3NTU3NjI1NTh9:adyen:AnY4yqsJ-O5B_fRhiYXZpTaJ2RO2xhk5zUPFwcJanNc/download"
    )
    live = _BUILTIN_IR_URLS["ADYEN.AS"][2]
    path = tmp_path / "ir.json"
    path.write_text(json.dumps({"urls": {"ADYEN.AS": [dead]}}), encoding="utf-8")
    mapping = load_ir_url_allowlist(path)
    assert live in mapping["ADYEN.AS"]
    assert dead not in mapping["ADYEN.AS"]
    assert _ir_allowlist_period_from_url(live) == "interim"


def test_asx_statistics_listing_page_is_index_noise():
    from value_investor.research.filings import _is_index_noise_row

    row = {
        "has_body": False,
        "source": "google_news_asx_resolved",
        "headline": "Announcements released as GGP - ASX",
        "url": "https://www.asx.com.au/asx/v2/statistics/announcements.do?by=asxCode&asxCode=GGP&timeframe=Y&year=2008",
    }
    assert _is_index_noise_row(row) is True
    row["has_body"] = True
    assert _is_index_noise_row(row) is False


def test_euronext_esg_product_page_is_index_noise_not_iwb():
    """C5H.IR Google News Euronext ESG shell must not count as material IWB."""
    from value_investor.research.filings import (
        _is_index_noise_row,
        drop_index_noise_filing_rows,
        filing_lacks_material_body,
    )

    row = {
        "id": "aea71864a35f7dc6",
        "has_body": False,
        "source": "google_news_euro",
        "headline": "CAIRN HOMES PLC - Euronext Markets",
        "url": "https://live.euronext.com/el/product/equities/IE00BWY4ZF18-XMSM/esg",
        "period": "other",
        "entity_type": "other",
    }
    assert _is_index_noise_row(row) is True
    assert filing_lacks_material_body(row) is False
    kept, dropped = drop_index_noise_filing_rows([row])
    assert dropped == 1
    assert kept == []

    # Normal google_news filing headlines / unresolved wrappers are not dropped
    # at ingest (residual prune still treats news.google.com as noise for IWB).
    gnews = {
        **row,
        "id": "gn1",
        "headline": "SAP Full Year Results",
        "url": "https://news.google.com/rss/articles/euro1",
    }
    assert drop_index_noise_filing_rows([gnews]) == ([gnews], 0)

    company_news = {
        **row,
        "id": "san-news",
        "headline": "Press Release: Sanofi approved in the EU",
        "url": (
            "https://live.euronext.com/en/products/equities/company-news/"
            "2026-06-23-press-release-sanofis-cenrifki-tolebrutinib-approved-eu"
        ),
    }
    assert _is_index_noise_row(company_news) is False
    assert filing_lacks_material_body(company_news) is True
    assert drop_index_noise_filing_rows([company_news]) == ([company_news], 0)

    # Legitimate Euronext company-news / PDF attachments stay IWB-eligible.
    # (company_news checked above)

    pdf = {
        **row,
        "id": "pdf1",
        "headline": "FY results PDF",
        "url": (
            "https://live.euronext.com/sites/default/files/company_press_releases/"
            "attachments/2026/02/25/cpr01_notified_EN_Results_FY25.pdf"
        ),
    }
    assert _is_index_noise_row(pdf) is False
    assert drop_index_noise_filing_rows([pdf]) == ([pdf], 0)


def test_refetch_residual_prunes_euronext_esg_product_noise(tmp_path, monkeypatch):
    from value_investor.research.filings import refetch_residual_filing_bodies

    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    index = {
        "ticker": "C5H.IR",
        "company_name": "Cairn Homes plc",
        "filings": [
            {
                "id": "esg1",
                "source": "google_news_euro",
                "headline": "CAIRN HOMES PLC - Euronext Markets",
                "published_at": "2026-07-28T07:19:46+00:00",
                "url": "https://live.euronext.com/el/product/equities/IE00BWY4ZF18-XMSM/esg",
                "period": "other",
                "has_body": False,
                "body_path": None,
                "priority": 0,
            },
            {
                "id": "real1",
                "source": "ir_allowlist",
                "headline": "Annual Report 2025",
                "published_at": "2026-03-01T00:00:00+00:00",
                "url": "https://example.com/ar2025.pdf",
                "period": "annual",
                "has_body": True,
                "body_path": "bodies/real1.txt",
                "priority": 90,
            },
        ],
    }
    (filings_dir / "filings_index.json").write_text(json.dumps(index), encoding="utf-8")
    (filings_dir / "bodies").mkdir()
    (filings_dir / "bodies" / "real1.txt").write_text("Cairn Homes annual report body " * 20)
    monkeypatch.setattr(
        "value_investor.research.filings.enrich_filing_rows",
        lambda filings, **kwargs: list(filings),
    )
    monkeypatch.setattr(
        "value_investor.research.filings.fetch_filing_body",
        lambda url: None,
    )
    result = refetch_residual_filing_bodies(
        filings_dir,
        ticker="C5H.IR",
        company_name="Cairn Homes plc",
        max_bodies=4,
    )
    assert result["pruned_noise"] == 1
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    assert [row["id"] for row in saved["filings"]] == ["real1"]


def test_coverage_path_does_not_reinflate_excluded_index_noise(tmp_path):
    """Material IWB exclusions must survive library health coverage fallback."""
    from value_investor.library_ingest_loop import _coverage_from_filing_index_path

    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    index = {
        "ticker": "C5H.IR",
        "summary": {"total": 2, "with_body": 1},
        "filings": [
            {
                "id": "esg1",
                "has_body": False,
                "source": "google_news_euro",
                "headline": "CAIRN HOMES PLC - Euronext Markets",
                "url": "https://live.euronext.com/el/product/equities/IE00BWY4ZF18-XMSM/esg",
            },
            {
                "id": "ok1",
                "has_body": True,
                "source": "ir_allowlist",
                "headline": "Annual Report",
                "url": "https://example.com/ar.pdf",
            },
        ],
    }
    path = filings_dir / "filings_index.json"
    path.write_text(json.dumps(index), encoding="utf-8")
    coverage = _coverage_from_filing_index_path(path)
    assert coverage is not None
    assert coverage["filings_total"] == 2
    assert coverage["filings_with_body"] == 1
    assert coverage["indexed_without_body"] == 0


@patch("value_investor.research.filings.fetch_filings_tsx_news", return_value=[])
@patch(
    "value_investor.research.filings._sec_edgar_supplement_allowed",
    return_value=False,
)
@patch(
    "value_investor.research.filings._fetch_ir_allowlist_body",
    side_effect=lambda row, **_kwargs: (
        (
            "CGI Inc. annual report on Form 40-F for the fiscal year ended September 2025. "
            f"Unique body for {row.get('id') or 'row'}."
        ),
        "pdf",
    ),
)
def test_ingest_filings_tsx60_gib_a_indexes_ir_allowlist_bodies(
    _mock_ir_body,
    _mock_sec_ok,
    _mock_tsx_news,
    tmp_path: Path,
):
    """When SEDAR news misses CGI, GIB-A.TO still indexes IR allowlist 40-F / 6-K."""
    meta = ingest_filings(
        ticker="GIB-A.TO",
        company_name="CGI Inc.",
        sources_dir=tmp_path,
        market="tsx60",
    )
    assert meta["filings_regime"] == "tsx_announcements"
    summary = meta.get("filings_summary") or {}
    assert summary.get("total", 0) >= 4
    assert summary.get("with_body", 0) >= 1
    index = json.loads(Path(meta["filings_index_path"]).read_text(encoding="utf-8"))
    assert "ir_allowlist" in index.get("sources_used", [])
    assert any(row.get("has_body") for row in index.get("filings") or [])


_IR_ALLOWLIST_BODY_FIXTURE = "Issuer annual report revenue operating cash flow segment notes " * 40


@patch(
    "value_investor.research.filings.fetch_filing_body",
    return_value=_IR_ALLOWLIST_BODY_FIXTURE,
)
@patch("value_investor.research.filings.fetch_filings_asx_news", return_value=[])
@patch("value_investor.research.filings.fetch_filings_asx_direct", return_value=[])
def test_ingest_filings_asx200_ebo_ax_indexes_ir_allowlist_bodies(
    _mock_asx_direct,
    _mock_asx_news,
    _mock_filing_body,
    tmp_path: Path,
):
    """When Markit latest-five lacks results rows, EBO.AX still indexes IR allowlist filings."""
    meta = ingest_filings(
        ticker="EBO.AX",
        company_name="EBOS Group Limited",
        sources_dir=tmp_path,
        market="asx200",
    )
    assert meta["filings_regime"] == "asx_announcements"
    summary = meta.get("filings_summary") or {}
    assert summary.get("total", 0) >= 4
    index = json.loads(Path(meta["filings_index_path"]).read_text(encoding="utf-8"))
    assert "ir_allowlist" in index.get("sources_used", [])
    assert all(row["source"] == "ir_allowlist" for row in index.get("filings") or [])
    assert (tmp_path / "filings" / "filings_index.json").exists()


@patch(
    "value_investor.research.filings.fetch_filing_body",
    return_value=_IR_ALLOWLIST_BODY_FIXTURE,
)
@patch("value_investor.research.filings.fetch_filings_asx_news", return_value=[])
@patch("value_investor.research.filings.fetch_filings_asx_direct", return_value=[])
def test_ingest_filings_asx200_cda_ax_indexes_ir_allowlist_bodies(
    _mock_asx_direct,
    _mock_asx_news,
    _mock_filing_body,
    tmp_path: Path,
):
    """When Markit latest-five lacks results rows, CDA.AX still indexes IR allowlist filings."""
    meta = ingest_filings(
        ticker="CDA.AX",
        company_name="Codan Limited",
        sources_dir=tmp_path,
        market="asx200",
    )
    assert meta["filings_regime"] == "asx_announcements"
    summary = meta.get("filings_summary") or {}
    assert summary.get("total", 0) >= 4
    index = json.loads(Path(meta["filings_index_path"]).read_text(encoding="utf-8"))
    assert "ir_allowlist" in index.get("sources_used", [])
    assert all(row["source"] == "ir_allowlist" for row in index.get("filings") or [])


def test_load_ir_url_allowlist_merges_file_with_builtin(tmp_path: Path):
    """File allowlist URLs are merged with built-in IR URLs (not replaced)."""
    path = tmp_path / "ir.json"
    file_hik_urls = [
        "https://www.hikma.com/investors/annual-report-2024.pdf",
        "https://www.hikma.com/investors/interim-results.pdf",
    ]
    path.write_text(
        json.dumps(
            {
                "urls": {
                    "HIK.L": file_hik_urls,
                    "SHEL.L": [
                        "https://www.sec.gov/Archives/edgar/data/1306965/000162828026017024/shel-20251231.htm",
                    ],
                }
            }
        ),
        encoding="utf-8",
    )
    mapping = load_ir_url_allowlist(path)
    builtin_hik = _BUILTIN_IR_URLS.get("HIK.L") or []
    assert all(url in mapping["HIK.L"] for url in file_hik_urls)
    assert len(mapping["HIK.L"]) == len(file_hik_urls) + len(builtin_hik)

    rows = fetch_filings_ir_allowlist("HIK.L", path=path)
    assert len(rows) == len(mapping["HIK.L"])
    assert rows[0]["source"] == "ir_allowlist"
    assert rows[0]["url"] == file_hik_urls[0]
    assert rows[0]["period"] == "annual"
    assert rows[1]["url"] == file_hik_urls[1]
    assert rows[1]["period"] == "interim"
    shel = fetch_filings_ir_allowlist("SHEL.L", path=path)
    builtin_shel = _BUILTIN_IR_URLS.get("SHEL.L") or []
    assert len(mapping["SHEL.L"]) == len(builtin_shel)
    assert len(shel) == len(mapping["SHEL.L"])
    assert shel[0]["period"] == "annual"


def test_fetch_filings_ir_allowlist_gftu_l(tmp_path: Path):
    """GFTU.L IR results decks are allowlisted for segment and FCF gap-fill."""
    allowlist_path = tmp_path / "empty_ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    mapping = load_ir_url_allowlist(allowlist_path)
    assert "GFTU.L" in mapping
    assert len(mapping["GFTU.L"]) >= 4

    rows = fetch_filings_ir_allowlist("GFTU.L", path=allowlist_path)
    assert len(rows) >= 4
    assert all(row["source"] == "ir_allowlist" for row in rows)
    assert all("graftonplc.com" in row["url"] for row in rows)
    periods = {row["period"] for row in rows}
    assert "annual" in periods
    assert "trading_update" in periods


def test_fetch_filings_ir_allowlist_megp_l_includes_june_trading_update(tmp_path: Path):
    """MEGP.L allowlist includes June 2026 profit-warning trading update."""
    allowlist_path = tmp_path / "empty_ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("MEGP.L", path=allowlist_path)
    trading = [
        row
        for row in rows
        if row["period"] == "trading_update" and "260601-ME-Group-Trading-Update.pdf" in row["url"]
    ]
    assert trading
    presentation = [row for row in rows if "Annual-Results-Presentation.pdf" in row["url"]]
    assert presentation


def test_fetch_filings_ir_allowlist_fgp_l(tmp_path: Path):
    """FGP.L IR results decks are allowlisted for FCF bridge and forward guidance."""
    allowlist_path = tmp_path / "empty_ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    mapping = load_ir_url_allowlist(allowlist_path)
    assert "FGP.L" in mapping
    assert len(mapping["FGP.L"]) >= 3

    rows = fetch_filings_ir_allowlist("FGP.L", path=allowlist_path)
    assert len(rows) >= 3
    assert all(row["source"] == "ir_allowlist" for row in rows)
    assert all("firstgroupplc.com" in row["url"] for row in rows)
    assert any(
        "260618-firstgroup-plc-fy-2026-results-presentation.pdf" in row["url"] for row in rows
    )
    fy2026 = next(
        row
        for row in rows
        if "260618-firstgroup-plc-fy-2026-results-presentation.pdf" in row["url"]
    )
    assert fy2026["period"] == "annual"
    assert fy2026["id"] == "ir_f5cc65dca4e5855a"


def test_eng_20260919_04_parse_ir_statutory_to_adjusted_cash_flow_bridge_fgp_fy2025_fixture():
    from value_investor.research.filings import parse_ir_statutory_to_adjusted_cash_flow_bridge

    fixture = Path("docs/data/research/FGP.L/sources/filings/bodies/ir_5ba5b17047f87036.txt")
    if not fixture.is_file():
        pytest.skip("FGP FY2025 IR body fixture not present")
    parsed = parse_ir_statutory_to_adjusted_cash_flow_bridge(fixture.read_text(encoding="utf-8"))
    assert parsed is not None
    assert parsed["bridge_type"] == "statutory_to_adjusted_cash_flow"
    assert parsed["derived"]["statutory_free_cash_flow_millions"] == pytest.approx(385.9)
    assert parsed["derived"]["adjusted_free_cash_flow_millions"] == pytest.approx(113.5)
    assert parsed["derived"]["total_fcf_millions"] == pytest.approx(113.5)


def test_eng_20260919_04_parse_ir_statutory_to_adjusted_cash_flow_bridge_fgp_in_memory():
    from value_investor.research.filings import parse_ir_statutory_to_adjusted_cash_flow_bridge

    body = """
Appendix: Reconciliation of Statutory to Adjusted cash flows
£m Statutory Ring fenced cash
movements IFRS 16 Other movements Adjusted
Cash flow from operations 756.2 8.0 (459.5) (38.5) 266.2
Free cash flow 391.6 46.6 (364.4) - 73.8
"""
    parsed = parse_ir_statutory_to_adjusted_cash_flow_bridge(body)
    assert parsed is not None
    assert parsed["derived"]["statutory_free_cash_flow_millions"] == pytest.approx(391.6)
    assert parsed["derived"]["adjusted_free_cash_flow_millions"] == pytest.approx(73.8)


def test_eng_20260923_04_parse_ir_fcf_division_bridge_fgp_fy2026_fixture():
    """FGP FY2026 deck: divisional FCF row precedes slide title (not Appendix-prefixed)."""
    from value_investor.research.filings import parse_ir_fcf_division_bridge

    fixture = Path("docs/data/research/FGP.L/sources/filings/bodies/ir_f5cc65dca4e5855a.txt")
    if not fixture.is_file():
        pytest.skip("FGP FY2026 IR body fixture not present")
    parsed = parse_ir_fcf_division_bridge(fixture.read_text(encoding="utf-8"))
    assert parsed is not None
    assert parsed["bridge_type"] == "fcf_by_division"
    by_label = {row["label"]: row["amount_millions"] for row in parsed["lines"]}
    assert by_label["total"] == pytest.approx(73.8)
    assert by_label["first_bus"] == pytest.approx(10.5)
    assert by_label["group_items"] == pytest.approx(-36.4)


def test_eng_20260923_04_parse_ir_ifrs16_lease_total_fgp_fy2026_fixture():
    from value_investor.research.filings import parse_ir_ifrs16_lease_maturity

    fixture = Path("docs/data/research/FGP.L/sources/filings/bodies/ir_f5cc65dca4e5855a.txt")
    if not fixture.is_file():
        pytest.skip("FGP FY2026 IR body fixture not present")
    parsed = parse_ir_ifrs16_lease_maturity(fixture.read_text(encoding="utf-8"))
    assert parsed is not None
    assert parsed["table_type"] == "ifrs16_lease_liability_total"
    assert parsed["total_lease_liabilities"] == pytest.approx(850.0)


def test_eng_20260923_04_extract_ir_presentation_metrics_fgp_megp_hik(tmp_path: Path):
    """FCF-disputed buy-tier names emit statutory/adjusted and segment bridges from IR bodies."""
    from value_investor.research.filings import extract_ir_presentation_metrics

    cases = [
        (
            "FGP.L",
            "ir_f5cc65dca4e5855a",
            Path("docs/data/research/FGP.L/sources/filings/bodies/ir_f5cc65dca4e5855a.txt"),
            lambda metrics: (
                metrics["bridge_count"] >= 2
                and any(
                    b.get("bridge_type") == "statutory_to_adjusted_cash_flow"
                    for b in metrics["bridges"]
                )
                and any(b.get("bridge_type") == "fcf_by_division" for b in metrics["bridges"])
            ),
        ),
        (
            "MEGP.L",
            "ir_a1826e96c65c7841",
            Path("docs/data/research/MEGP.L/sources/filings/bodies/ir_a1826e96c65c7841.txt"),
            lambda metrics: (
                metrics["bridge_count"] >= 1
                and metrics["segment_split_count"] >= 1
                and any(b.get("bridge_type") == "net_cash_bridge" for b in metrics["bridges"])
            ),
        ),
        (
            "HIK.L",
            "ir_3a67962eb8770824",
            Path("docs/data/research/HIK.L/sources/filings/bodies/ir_3a67962eb8770824.txt"),
            lambda metrics: (
                metrics["segment_split_count"] >= 1
                and any(
                    s.get("split_type") == "segmental_core_revenue"
                    for s in metrics["segment_revenue_splits"]
                )
            ),
        ),
    ]
    for ticker, body_id, fixture, check in cases:
        if not fixture.is_file():
            pytest.skip(f"{fixture} not present")
        filings_dir = tmp_path / ticker / "filings"
        bodies_dir = filings_dir / "bodies"
        bodies_dir.mkdir(parents=True)
        body_path = bodies_dir / f"{body_id}.txt"
        body_path.write_text(fixture.read_text(encoding="utf-8"), encoding="utf-8")
        (filings_dir / "filings_index.json").write_text(
            json.dumps(
                {
                    "filings": [
                        {
                            "id": body_id,
                            "source": "ir_allowlist",
                            "headline": f"IR allowlist document — {body_id}",
                            "period": "annual",
                            "has_body": True,
                            "body_path": str(body_path),
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )
        sources_dir = tmp_path / ticker / "sources"
        sources_dir.mkdir()
        metrics = extract_ir_presentation_metrics(
            filings_dir,
            ticker,
            sources_dir=sources_dir,
        )
        assert check(metrics), ticker
        saved = json.loads(
            (sources_dir / "ir_presentation_metrics.json").read_text(encoding="utf-8")
        )
        assert saved["mandatory"] is True
        assert saved["bridge_count"] == metrics["bridge_count"]


def test_eng_20261007_04_hik_fy_ir_press_release_dividend_and_ocf_metrics(tmp_path: Path):
    """eng-20261007-04: HIK.L FY combined IR PDF yields USD dividend policy + OCF bridge."""
    from value_investor.research.filings import (
        extract_ir_presentation_metrics,
        parse_ir_dividend_policy,
        parse_ir_operating_cash_flow_highlights,
    )

    fixture = Path("docs/data/research/HIK.L/sources/filings/bodies/ir_0e40d9707e30c3b7.txt")
    if not fixture.is_file():
        pytest.skip("HIK FY2025 combined press release body fixture not present")
    body = fixture.read_text(encoding="utf-8")

    dividend = parse_ir_dividend_policy(body)
    assert dividend is not None
    assert dividend["currency"] == "USD"
    assert dividend["full_year_dividend_cents"] == 84.0
    assert dividend["final_dividend_cents"] == 48.0
    assert dividend["interim_dividend_cents"] == 36.0

    ocf = parse_ir_operating_cash_flow_highlights(body)
    assert ocf is not None
    assert ocf["currency"] == "USD"
    by_label = {line["label"]: line["amount_millions"] for line in ocf["lines"]}
    assert by_label["operating_cash_flow_current"] == 436.0
    assert by_label["operating_cash_flow_prior"] == 564.0

    body_id = "ir_0e40d9707e30c3b7"
    filings_dir = tmp_path / "HIK.L" / "filings"
    bodies_dir = filings_dir / "bodies"
    bodies_dir.mkdir(parents=True)
    body_path = bodies_dir / f"{body_id}.txt"
    body_path.write_text(body, encoding="utf-8")
    (filings_dir / "filings_index.json").write_text(
        json.dumps(
            {
                "filings": [
                    {
                        "id": body_id,
                        "source": "ir_allowlist",
                        "headline": "IR allowlist document — hikma-pharmaceuticals-plc-2025-full-year-results-combined-press-release-vfinal.pdf",
                        "period": "annual",
                        "has_body": True,
                        "body_path": str(body_path),
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    sources_dir = tmp_path / "HIK.L" / "sources"
    sources_dir.mkdir()
    metrics = extract_ir_presentation_metrics(filings_dir, "HIK.L", sources_dir=sources_dir)
    assert metrics["dividend_policy_count"] >= 1
    assert metrics["bridge_count"] >= 1
    assert any(b.get("bridge_type") == "operating_cash_flow_highlight" for b in metrics["bridges"])
    saved = json.loads((sources_dir / "ir_presentation_metrics.json").read_text(encoding="utf-8"))
    assert saved["dividend_policy"][0]["full_year_dividend_cents"] == 84.0


def test_eng_20260919_04_refetch_ir_allowlist_fetches_fgp_fy2026_body(tmp_path, monkeypatch):
    """FGP FY2026 results deck merges into filings index and accepts fetched PDF body."""
    from value_investor.research.filings import refetch_ir_allowlist_filing_bodies

    fy2026_url = (
        "https://www.firstgroupplc.com/~/media/Files/F/Firstgroup-Plc/"
        "reports-and-presentations/presentation/"
        "260618-firstgroup-plc-fy-2026-results-presentation.pdf"
    )
    sample_body = (
        "FirstGroup plc FY 2026 Full Year Results 18 June 2026\n"
        "Statutory Ring fenced cash movements IFRS 16 Other movements Adjusted\n"
        "Cash flow from operations 756.2 8.0 (459.5) (38.5) 266.2\n"
        "Free cash flow 391.6 46.6 (364.4) - 73.8\n" + ("detail " * 400)
    )
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    (filings_dir / "filings_index.json").write_text(
        json.dumps({"filings": [], "summary": {}}),
        encoding="utf-8",
    )

    def _fake_ir_body(row, **_kwargs):
        if str(row.get("url") or "") == fy2026_url:
            return sample_body, "pdf"
        return None, None

    monkeypatch.setattr(
        "value_investor.research.filings._fetch_ir_allowlist_body",
        _fake_ir_body,
    )
    result = refetch_ir_allowlist_filing_bodies(
        filings_dir,
        ticker="FGP.L",
        company_name="FirstGroup plc",
        max_bodies=5,
    )
    assert result["fetched"] >= 1
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    row = next(
        f
        for f in saved["filings"]
        if "260618-firstgroup-plc-fy-2026-results-presentation.pdf" in str(f.get("url") or "")
    )
    assert row["has_body"] is True
    assert row["period"] == "annual"


def test_fetch_filings_ir_allowlist_megp_l(tmp_path: Path):
    """MEGP.L IR results decks are allowlisted for cash-flow gap-fill."""
    allowlist_path = tmp_path / "empty_ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    mapping = load_ir_url_allowlist(allowlist_path)
    assert "MEGP.L" in mapping
    assert len(mapping["MEGP.L"]) >= 3

    rows = fetch_filings_ir_allowlist("MEGP.L", path=allowlist_path)
    assert len(rows) >= 7
    assert all(row["source"] == "ir_allowlist" for row in rows)
    assert all("me-group.com" in row["url"] for row in rows)
    assert any(
        "260713-ME-Group-2026-Interim-Results-Presentation.pdf" in row["url"] for row in rows
    )


def test_parse_ir_cash_bridge_slides_megp_fixture():
    from value_investor.research.filings import parse_ir_cash_bridge_slides

    fixture = Path("docs/data/research/MEGP.L/sources/filings/bodies/ir_59ec4565fa7e453b.txt")
    if not fixture.is_file():
        pytest.skip("MEGP IR body fixture not present")
    parsed = parse_ir_cash_bridge_slides(fixture.read_text(encoding="utf-8"))
    assert parsed is not None
    assert parsed["bridge_type"] == "net_cash_bridge"
    by_label = {row["label"]: row["amount_millions"] for row in parsed["lines"]}
    assert by_label["opening_net_cash"] == 29.5
    assert by_label["closing_net_cash"] == 26.5
    assert by_label["operating_cash_flow"] == 115.5
    assert by_label["capex_infrastructure"] == -65.6
    assert by_label["dividends_paid"] == -29.8


def test_eng_20260918_22_parse_ir_cash_bridge_slides_megp_h1_2026_fixture():
    """MEGP H1 FY2026 interim deck: net-cash bridge + interim dividend policy."""
    from value_investor.research.filings import (
        parse_ir_cash_bridge_slides,
        parse_ir_dividend_policy,
    )

    fixture = Path("docs/data/research/MEGP.L/sources/filings/bodies/ir_a1826e96c65c7841.txt")
    if not fixture.is_file():
        pytest.skip("MEGP H1 FY2026 IR body fixture not present")
    body = fixture.read_text(encoding="utf-8")
    parsed = parse_ir_cash_bridge_slides(body)
    assert parsed is not None
    assert parsed["bridge_type"] == "net_cash_bridge"
    by_label = {row["label"]: row["amount_millions"] for row in parsed["lines"]}
    assert by_label["opening_net_cash"] == 26.5
    assert by_label["operating_cash_flow"] == 38.7
    assert by_label["purchase_of_own_shares"] == -2.7
    assert by_label["sales_of_assets"] == 0.4
    assert by_label["capex_infrastructure"] == -5.1
    assert by_label["dividends_paid"] == -33.9
    assert by_label["interest_finance_lease"] == -14.5
    assert by_label["tax"] == -1.9
    assert by_label["closing_net_cash"] == pytest.approx(7.5, abs=0.05)
    assert parsed["derived"]["operating_minus_capex_millions"] == pytest.approx(33.6, abs=0.05)
    assert parsed["derived"]["fcf_minus_dividends_millions"] == pytest.approx(-0.3, abs=0.05)

    dividend = parse_ir_dividend_policy(body)
    assert dividend is not None
    assert dividend["interim_dividend_pence"] == 3.6
    assert dividend.get("interim_cash_millions") == 13.5


def test_eng_20260918_22_extract_ir_presentation_metrics_megp_h1_2026(tmp_path: Path):
    from value_investor.research.filings import extract_ir_presentation_metrics

    filings_dir = tmp_path / "filings"
    bodies_dir = filings_dir / "bodies"
    bodies_dir.mkdir(parents=True)
    body_id = "ir_a1826e96c65c7841"
    fixture = Path("docs/data/research/MEGP.L/sources/filings/bodies/ir_a1826e96c65c7841.txt")
    if not fixture.is_file():
        pytest.skip("MEGP H1 FY2026 IR body fixture not present")
    body_path = bodies_dir / f"{body_id}.txt"
    body_path.write_text(fixture.read_text(encoding="utf-8"), encoding="utf-8")
    (filings_dir / "filings_index.json").write_text(
        json.dumps(
            {
                "filings": [
                    {
                        "id": body_id,
                        "source": "ir_allowlist",
                        "headline": "IR allowlist document — 260713-ME-Group-2026-Interim-Results-Presentation.pdf",
                        "period": "interim",
                        "has_body": True,
                        "body_path": str(body_path),
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    sources_dir = tmp_path / "sources"
    sources_dir.mkdir()
    metrics = extract_ir_presentation_metrics(
        filings_dir,
        "MEGP.L",
        sources_dir=sources_dir,
    )
    assert metrics["bridge_count"] >= 1
    assert metrics["dividend_policy_count"] >= 1
    saved = json.loads((sources_dir / "ir_presentation_metrics.json").read_text(encoding="utf-8"))
    interim_bridges = [row for row in saved["bridges"] if row.get("period") == "interim"]
    assert interim_bridges
    assert interim_bridges[0]["derived"].get("operating_minus_capex_millions") is not None
    assert saved["dividend_policy"][0].get("interim_dividend_pence") == 3.6


def test_eng_20260919_05_parse_ir_megp_presentation_h1_core_business_in_memory():
    from value_investor.research.filings import parse_ir_megp_presentation_h1_core_business

    body = (
        "ME Group International plc\nPhoto.ME Wash.ME\nCore Business Activity\n"
        "Integrated biometric photo identification solutions\n"
        "£82.7m\n£77.6m\nVENDING REVENUE1\n£5.7m\n£8.2m\nCAPEX\n"
        "£29.6m\n£27.2m\nEBITDA\n"
        "Unattended 24/7 laundry services and launderettes\n"
        "£47.1m\n£54.8m\nVENDING REVENUE1\n£14.4m\n£14.9m\nCAPEX\nEBITDA\n"
        "£25.4m\n£30.7m\n"
    )
    parsed = parse_ir_megp_presentation_h1_core_business(body)
    assert parsed is not None
    segments = {row["segment"]: row for row in parsed["segments"]}
    assert segments["Photo.ME"]["vending_revenue_prior_millions"] == 82.7
    assert segments["Wash.ME"]["ebitda_current_millions"] == 30.7


def test_eng_20260919_05_parse_ir_megp_geographic_vending_revenue_in_memory():
    from value_investor.research.filings import parse_ir_megp_geographic_vending_revenue

    body = (
        "Photo.ME and Wash.ME segment note\n"
        "analysis of performance by geographic segment:\n"
        "31 October 2025 £’000\n"
        "Photo.ME 107,925   15,132   43,154   -    166,211\n"
        "Wash.ME 68,532   32,216   100   -    100,848\n"
        "transport hubs and supermarkets\n"
    )
    parsed = parse_ir_megp_geographic_vending_revenue(body)
    assert parsed is not None
    assert parsed["split_type"] == "megp_geographic_vending_revenue"
    assert "transport_hub" in parsed.get("site_type_tags", [])
    photo = next(row for row in parsed["segments"] if row["segment"] == "Photo.ME")
    assert photo["total_thousands"] == 166211.0


def test_eng_20260919_05_parse_ir_megp_presentation_h1_core_business_fixture():
    from value_investor.research.filings import parse_ir_megp_presentation_h1_core_business

    fixture = Path("docs/data/research/MEGP.L/sources/filings/bodies/ir_a1826e96c65c7841.txt")
    if not fixture.is_file():
        pytest.skip("MEGP H1 FY2026 IR body fixture not present")
    parsed = parse_ir_megp_presentation_h1_core_business(fixture.read_text(encoding="utf-8"))
    assert parsed is not None
    segments = {row["segment"]: row for row in parsed["segments"]}
    assert segments["Wash.ME"]["vending_revenue_current_millions"] == pytest.approx(54.8)


def test_eng_20260919_05_parse_ir_megp_presentation_fy_product_mix_fixture():
    from value_investor.research.filings import parse_ir_megp_presentation_fy_product_mix

    fixture = Path("docs/data/research/MEGP.L/sources/filings/bodies/ir_59ec4565fa7e453b.txt")
    if not fixture.is_file():
        pytest.skip("MEGP FY2025 IR body fixture not present")
    parsed = parse_ir_megp_presentation_fy_product_mix(fixture.read_text(encoding="utf-8"))
    assert parsed is not None
    segments = {row["segment"]: row for row in parsed["segments"]}
    assert segments["Photo.ME"]["vending_revenue_millions"] == pytest.approx(166.2)
    assert segments["Wash.ME"]["ebitda_millions"] == pytest.approx(55.5)


def test_eng_20260919_05_extract_ir_presentation_metrics_megp_segment_splits(tmp_path: Path):
    from value_investor.research.filings import extract_ir_presentation_metrics

    filings_dir = tmp_path / "filings"
    bodies_dir = filings_dir / "bodies"
    bodies_dir.mkdir(parents=True)
    fixtures = [
        (
            "ir_a1826e96c65c7841",
            Path("docs/data/research/MEGP.L/sources/filings/bodies/ir_a1826e96c65c7841.txt"),
            "interim",
        ),
        (
            "ir_59ec4565fa7e453b",
            Path("docs/data/research/MEGP.L/sources/filings/bodies/ir_59ec4565fa7e453b.txt"),
            "annual",
        ),
    ]
    filings: list[dict[str, object]] = []
    for body_id, fixture, period in fixtures:
        if not fixture.is_file():
            pytest.skip(f"{fixture} not present")
        body_path = bodies_dir / f"{body_id}.txt"
        body_path.write_text(fixture.read_text(encoding="utf-8"), encoding="utf-8")
        filings.append(
            {
                "id": body_id,
                "source": "ir_allowlist",
                "headline": f"MEGP IR presentation — {body_id}",
                "period": period,
                "has_body": True,
                "body_path": str(body_path),
            }
        )
    (filings_dir / "filings_index.json").write_text(
        json.dumps({"filings": filings}), encoding="utf-8"
    )
    sources_dir = tmp_path / "sources"
    sources_dir.mkdir()
    metrics = extract_ir_presentation_metrics(filings_dir, "MEGP.L", sources_dir=sources_dir)
    assert metrics["segment_split_count"] >= 2
    split_types = {row["split_type"] for row in metrics["segment_revenue_splits"]}
    assert "megp_presentation_h1_core_business" in split_types
    assert "megp_presentation_fy_product_mix" in split_types


def test_eng_20260919_05_refetch_ir_allowlist_fetches_megp_h1_presentation_body(
    tmp_path, monkeypatch
):
    """MEGP H1 results presentation merges into filings index and accepts fetched PDF body."""
    from value_investor.research.filings import refetch_ir_allowlist_filing_bodies

    h1_url = (
        "https://me-group.com/wp-content/uploads/2026/07/"
        "260713-ME-Group-2026-Interim-Results-Presentation.pdf"
    )
    sample_body = (
        "ME Group International plc Interim Results H1 2026\nCore Business Activity\n"
        "Integrated biometric photo identification solutions\n"
        "£82.7m\n£77.6m\nVENDING REVENUE1\n£29.6m\n£27.2m\nEBITDA\n"
        "Unattended 24/7 laundry services and launderettes\n"
        "£47.1m\n£54.8m\nVENDING REVENUE1\nEBITDA\n£25.4m\n£30.7m\n"
        "Net cash bridge\n£26.5m\n" + ("detail " * 400)
    )
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    (filings_dir / "filings_index.json").write_text(
        json.dumps({"filings": [], "summary": {}}),
        encoding="utf-8",
    )

    def _fake_ir_body(row, **_kwargs):
        if str(row.get("url") or "") == h1_url:
            return sample_body, "pdf"
        return None, None

    monkeypatch.setattr(
        "value_investor.research.filings._fetch_ir_allowlist_body",
        _fake_ir_body,
    )
    result = refetch_ir_allowlist_filing_bodies(
        filings_dir,
        ticker="MEGP.L",
        company_name="ME Group International plc",
        max_bodies=8,
    )
    assert result["fetched"] >= 1
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    row = next(
        f
        for f in saved["filings"]
        if "260713-ME-Group-2026-Interim-Results-Presentation.pdf" in str(f.get("url") or "")
    )
    assert row["has_body"] is True
    assert row["period"] == "interim"


def test_extract_ir_presentation_metrics_from_ir_body(tmp_path: Path):
    from value_investor.research.filings import extract_ir_presentation_metrics

    filings_dir = tmp_path / "filings"
    bodies_dir = filings_dir / "bodies"
    bodies_dir.mkdir(parents=True)
    body_id = "ir_59ec4565fa7e453b"
    fixture = Path("docs/data/research/MEGP.L/sources/filings/bodies/ir_59ec4565fa7e453b.txt")
    if not fixture.is_file():
        pytest.skip("MEGP IR body fixture not present")
    body_path = bodies_dir / f"{body_id}.txt"
    body_path.write_text(fixture.read_text(encoding="utf-8"), encoding="utf-8")
    (filings_dir / "filings_index.json").write_text(
        json.dumps(
            {
                "filings": [
                    {
                        "id": body_id,
                        "source": "ir_allowlist",
                        "headline": "MEGP FY2025 results presentation",
                        "period": "annual",
                        "has_body": True,
                        "body_path": str(body_path),
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    sources_dir = tmp_path / "sources"
    sources_dir.mkdir()
    metrics = extract_ir_presentation_metrics(
        filings_dir,
        "MEGP.L",
        sources_dir=sources_dir,
    )
    assert metrics["bridge_count"] == 1
    assert (sources_dir / "ir_presentation_metrics.json").exists()
    bridge = metrics["bridges"][0]
    assert bridge["source_body_id"] == body_id
    labels = {row["label"] for row in bridge["lines"]}
    assert "operating_cash_flow" in labels
    assert "dividends_paid" in labels


def test_parse_ir_fcf_division_bridge_fgp_fixture():
    from value_investor.research.filings import parse_ir_fcf_division_bridge

    fixture = Path("docs/data/research/FGP.L/sources/filings/bodies/ir_af873270e9c4b29f.txt")
    if not fixture.is_file():
        pytest.skip("FGP IR body fixture not present")
    parsed = parse_ir_fcf_division_bridge(fixture.read_text(encoding="utf-8"))
    assert parsed is not None
    assert parsed["bridge_type"] == "fcf_by_division"
    by_label = {row["label"]: row["amount_millions"] for row in parsed["lines"]}
    assert by_label["total"] == -35.6
    assert by_label["first_bus"] == -44.6


def test_parse_ir_segment_revenue_splits_hik_fixture():
    from value_investor.research.filings import parse_ir_segment_revenue_splits

    fixture = Path("docs/data/research/HIK.L/sources/filings/bodies/ir_3a67962eb8770824.txt")
    if not fixture.is_file():
        pytest.skip("HIK IR body fixture not present")
    parsed = parse_ir_segment_revenue_splits(fixture.read_text(encoding="utf-8"))
    assert parsed is not None
    assert parsed["currency"] == "USD"
    segments = {row["segment"]: row for row in parsed["segments"]}
    assert segments["Injectables"]["revenue_current"] == 1423.0
    assert segments["Branded"]["revenue_current"] == 849.0


def test_parse_ir_ifrs16_lease_maturity_megp_fixture():
    from value_investor.research.filings import parse_ir_ifrs16_lease_maturity

    fixture = Path("docs/data/research/MEGP.L/sources/filings/bodies/ir_55af4b8f27e3dd6f.txt")
    if not fixture.is_file():
        pytest.skip("MEGP annual report IR body fixture not present")
    parsed = parse_ir_ifrs16_lease_maturity(fixture.read_text(encoding="utf-8"))
    assert parsed is not None
    assert parsed["table_type"] == "ifrs16_lease_maturity"
    buckets = {row["bucket"]: row["amount_thousands"] for row in parsed["buckets"]}
    assert buckets["within_one_year"] == 4953.0
    assert buckets["total"] == 12271.0


def test_extract_ir_presentation_metrics_structured_fields(tmp_path: Path):
    from value_investor.research.filings import extract_ir_presentation_metrics

    filings_dir = tmp_path / "filings"
    bodies_dir = filings_dir / "bodies"
    bodies_dir.mkdir(parents=True)

    fixtures = [
        (
            "ir_fgp",
            Path("docs/data/research/FGP.L/sources/filings/bodies/ir_af873270e9c4b29f.txt"),
            "annual",
        ),
        (
            "ir_hik",
            Path("docs/data/research/HIK.L/sources/filings/bodies/ir_3a67962eb8770824.txt"),
            "annual",
        ),
    ]
    filings: list[dict[str, object]] = []
    for body_id, fixture, period in fixtures:
        if not fixture.is_file():
            pytest.skip(f"{fixture} not present")
        body_path = bodies_dir / f"{body_id}.txt"
        body_path.write_text(fixture.read_text(encoding="utf-8"), encoding="utf-8")
        filings.append(
            {
                "id": body_id,
                "source": "ir_allowlist",
                "headline": f"IR allowlist document — {body_id}",
                "period": period,
                "has_body": True,
                "body_path": str(body_path),
            }
        )

    (filings_dir / "filings_index.json").write_text(
        json.dumps({"filings": filings}),
        encoding="utf-8",
    )
    sources_dir = tmp_path / "sources"
    sources_dir.mkdir()
    metrics = extract_ir_presentation_metrics(
        filings_dir,
        "FGP.L",
        sources_dir=sources_dir,
    )
    assert metrics["bridge_count"] >= 1
    assert metrics["segment_split_count"] >= 1
    assert metrics["mandatory"] is True
    assert (sources_dir / "ir_presentation_metrics.json").exists()
    bridge_types = {row["bridge_type"] for row in metrics["bridges"]}
    assert "fcf_by_division" in bridge_types
    assert any(
        row["split_type"] == "segmental_core_revenue" for row in metrics["segment_revenue_splits"]
    )


def test_extract_ir_presentation_metrics_includes_ifrs16_lease_maturity(tmp_path: Path):
    """End-to-end: MEGP annual-report IR body yields IFRS 16 lease maturity rows."""
    from value_investor.research.filings import extract_ir_presentation_metrics

    filings_dir = tmp_path / "filings"
    bodies_dir = filings_dir / "bodies"
    bodies_dir.mkdir(parents=True)
    body_id = "ir_55af4b8f27e3dd6f"
    fixture = Path("docs/data/research/MEGP.L/sources/filings/bodies/ir_55af4b8f27e3dd6f.txt")
    if not fixture.is_file():
        pytest.skip("MEGP annual report IR body fixture not present")
    body_path = bodies_dir / f"{body_id}.txt"
    body_path.write_text(fixture.read_text(encoding="utf-8"), encoding="utf-8")
    (filings_dir / "filings_index.json").write_text(
        json.dumps(
            {
                "filings": [
                    {
                        "id": body_id,
                        "source": "ir_allowlist",
                        "headline": "MEGP FY2025 annual report",
                        "period": "annual",
                        "has_body": True,
                        "body_path": str(body_path),
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    sources_dir = tmp_path / "sources"
    sources_dir.mkdir()
    metrics = extract_ir_presentation_metrics(
        filings_dir,
        "MEGP.L",
        sources_dir=sources_dir,
    )
    assert metrics["lease_maturity_count"] >= 1
    assert metrics["mandatory"] is True
    saved = json.loads((sources_dir / "ir_presentation_metrics.json").read_text(encoding="utf-8"))
    lease_rows = saved["ifrs_16_lease_maturity"]
    assert lease_rows
    assert lease_rows[0]["table_type"] == "ifrs16_lease_maturity"
    buckets = {row["bucket"]: row["amount_thousands"] for row in lease_rows[0]["buckets"]}
    assert buckets["within_one_year"] == 4953.0
    assert buckets["total"] == 12271.0


def test_parse_ir_operating_cash_flow_highlights_hik_fixture():
    from value_investor.research.filings import parse_ir_operating_cash_flow_highlights

    fixture = Path("docs/data/research/HIK.L/sources/filings/bodies/ir_a70365d580129295.txt")
    if not fixture.is_file():
        pytest.skip("HIK interim IR body fixture not present")
    parsed = parse_ir_operating_cash_flow_highlights(fixture.read_text(encoding="utf-8"))
    assert parsed is not None
    assert parsed["bridge_type"] == "operating_cash_flow_highlight"
    assert parsed["currency"] == "USD"
    by_label = {row["label"]: row["amount_millions"] for row in parsed["lines"]}
    assert by_label["operating_cash_flow_prior"] == 198.0
    assert by_label["operating_cash_flow_current"] == 161.0


def test_parse_ir_segment_operating_margins_hik_fixture():
    from value_investor.research.filings import parse_ir_segment_operating_margins

    fixture = Path("docs/data/research/HIK.L/sources/filings/bodies/ir_a70365d580129295.txt")
    if not fixture.is_file():
        pytest.skip("HIK interim IR body fixture not present")
    parsed = parse_ir_segment_operating_margins(fixture.read_text(encoding="utf-8"))
    assert parsed is not None
    assert parsed["split_type"] == "segment_operating_margin"
    segments = {row["segment"]: row for row in parsed["segments"]}
    assert segments["Injectables"]["margin_prior_pct"] == 36.3
    assert segments["Injectables"]["margin_current_pct"] == 30.0
    assert segments["Hikma Rx"]["margin_current_pct"] == 17.6


def test_parse_ir_interim_segment_revenue_hik_fixture():
    from value_investor.research.filings import parse_ir_interim_segment_revenue

    fixture = Path("docs/data/research/HIK.L/sources/filings/bodies/ir_a70365d580129295.txt")
    if not fixture.is_file():
        pytest.skip("HIK interim IR body fixture not present")
    parsed = parse_ir_interim_segment_revenue(fixture.read_text(encoding="utf-8"))
    assert parsed is not None
    assert parsed["split_type"] == "interim_segment_revenue"
    segments = {row["segment"]: row for row in parsed["segments"]}
    assert segments["Injectables"]["revenue_current"] == 683.0
    assert segments["Branded"]["revenue_current"] == 437.0
    assert segments["Hikma Rx"]["revenue_current"] == 522.0


def test_extract_ir_presentation_metrics_hik_interim_fixture(tmp_path: Path):
    """End-to-end: HIK H1 results presentation yields OCF bridge and segment tables."""
    from value_investor.research.filings import extract_ir_presentation_metrics

    filings_dir = tmp_path / "filings"
    bodies_dir = filings_dir / "bodies"
    bodies_dir.mkdir(parents=True)
    body_id = "ir_a70365d580129295"
    fixture = Path("docs/data/research/HIK.L/sources/filings/bodies/ir_a70365d580129295.txt")
    if not fixture.is_file():
        pytest.skip("HIK interim IR body fixture not present")
    body_path = bodies_dir / f"{body_id}.txt"
    body_path.write_text(fixture.read_text(encoding="utf-8"), encoding="utf-8")
    (filings_dir / "filings_index.json").write_text(
        json.dumps(
            {
                "filings": [
                    {
                        "id": body_id,
                        "source": "ir_allowlist",
                        "headline": "Hikma 2025 interim results presentation",
                        "period": "interim",
                        "has_body": True,
                        "body_path": str(body_path),
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    sources_dir = tmp_path / "sources"
    sources_dir.mkdir()
    metrics = extract_ir_presentation_metrics(
        filings_dir,
        "HIK.L",
        sources_dir=sources_dir,
    )
    assert metrics["bridge_count"] >= 1
    assert metrics["segment_split_count"] >= 2
    assert (sources_dir / "ir_presentation_metrics.json").exists()
    bridge_types = {row["bridge_type"] for row in metrics["bridges"]}
    assert "operating_cash_flow_highlight" in bridge_types
    split_types = {row["split_type"] for row in metrics["segment_revenue_splits"]}
    assert "interim_segment_revenue" in split_types
    assert "segment_operating_margin" in split_types


def test_parked_source_hunter_skip_aptv_sp500():
    """eng-20260907-01: APTV leftover IWB is 8-K tender-offer cover HTML, not missing 10-K/10-Q."""
    assert "APTV" in PARKED_SOURCE_HUNTER_SKIP
    reason = PARKED_SOURCE_HUNTER_SKIP["APTV"]
    assert "8-K" in reason
    assert "EX-99.1" in reason
    assert "10-K/10-Q" in reason
    assert fetch_filings_ir_allowlist("APTV") == []


def test_parked_source_hunter_skip_bxp_sp500():
    """eng-20260907-02: BXP leftover IWB is misattributed Investegate RNS, not missing SEC filings."""
    assert "BXP" in PARKED_SOURCE_HUNTER_SKIP
    reason = PARKED_SOURCE_HUNTER_SKIP["BXP"]
    assert "Investegate" in reason
    assert "Beximco" in reason
    assert "period_mismatch" in reason
    assert "10-K/10-Q" in reason
    assert fetch_filings_ir_allowlist("BXP") == []


def test_parked_source_hunter_skip_crh_sp500():
    """eng-20260907-03: CRH leftover IWB is mine-safety 8-K iXBRL, not missing 10-K/10-Q."""
    assert "CRH" in PARKED_SOURCE_HUNTER_SKIP
    reason = PARKED_SOURCE_HUNTER_SKIP["CRH"]
    assert "mine-safety" in reason
    assert "8-K" in reason
    assert "substantiveness" in reason
    assert "10-K/10-Q" in reason
    assert fetch_filings_ir_allowlist("CRH") == []


def test_parked_source_hunter_skip_eme_sp500():
    """eng-20261015-02: EME leftover IWB is Item 1.04 MSHA 8-K, not missing 10-K/10-Q."""
    assert "EME" in PARKED_SOURCE_HUNTER_SKIP
    reason = PARKED_SOURCE_HUNTER_SKIP["EME"]
    assert "MSHA" in reason
    assert "mine-safety" in reason
    assert "8-K" in reason
    assert "substantiveness" in reason
    assert "10-K/10-Q" in reason
    assert fetch_filings_ir_allowlist("EME") == []


def test_parked_source_hunter_skip_fico_sp500():
    """eng-20260907-04: FICO leftover IWB is Item 2.02 earnings-release 8-K cover HTML."""
    assert "FICO" in PARKED_SOURCE_HUNTER_SKIP
    reason = PARKED_SOURCE_HUNTER_SKIP["FICO"]
    assert "2.02" in reason
    assert "8-K" in reason
    assert "EX-99.1" in reason
    assert "substantiveness" in reason
    assert "10-Q" in reason
    assert fetch_filings_ir_allowlist("FICO") == []


def test_parked_source_hunter_skip_intu_sp500():
    """eng-20260907-05: INTU leftover IWB is Item 9.01 8-K cover HTML, not missing 10-K/10-Q."""
    assert "INTU" in PARKED_SOURCE_HUNTER_SKIP
    reason = PARKED_SOURCE_HUNTER_SKIP["INTU"]
    assert "9.01" in reason
    assert "8-K" in reason
    assert "EX-99.01" in reason
    assert "10-Q" in reason
    assert fetch_filings_ir_allowlist("INTU") == []


def test_parked_source_hunter_skip_jd_us_adr_asia():
    """eng-20261013-02: JD leftover IWB is 6-K board-meeting notices, not missing 20-F/results."""
    assert "JD" in PARKED_SOURCE_HUNTER_SKIP
    reason = PARKED_SOURCE_HUNTER_SKIP["JD"]
    assert "6-K" in reason
    assert "substantiveness" in reason
    assert "EX-99.1" in reason
    assert "20-F" in reason
    assert "sec_edgar" in reason
    assert "403" in reason
    assert fetch_filings_ir_allowlist("JD") == []


def test_parked_source_hunter_skip_pdd_us_adr_asia():
    """eng-20261017-02: PDD leftover IWB is AGM/proxy 6-K cover HTML, not missing 20-F/results."""
    assert "PDD" in PARKED_SOURCE_HUNTER_SKIP
    reason = PARKED_SOURCE_HUNTER_SKIP["PDD"]
    assert "6-K" in reason
    assert "substantiveness" in reason
    assert "EX-99" in reason
    assert "20-F" in reason
    assert "sec_edgar" in reason
    assert "403" in reason
    assert fetch_filings_ir_allowlist("PDD") == []


def test_parked_source_hunter_skip_tme_us_adr_asia():
    """eng-20261021-06: TME leftover IWB is 6-K notice stubs, not missing 20-F/results."""
    assert "TME" in PARKED_SOURCE_HUNTER_SKIP
    reason = PARKED_SOURCE_HUNTER_SKIP["TME"]
    assert "6-K" in reason
    assert "substantiveness" in reason
    assert "EX-99" in reason
    assert "20-F" in reason
    assert "sec_edgar" in reason
    assert "ir.tencentmusic.com" in reason
    assert fetch_filings_ir_allowlist("TME") == []


def test_parked_source_hunter_skip_umc_us_adr_asia():
    """eng-20261021-07: UMC leftover IWB is monthly revenue 6-K stubs, not missing 20-F/results."""
    assert "UMC" in PARKED_SOURCE_HUNTER_SKIP
    reason = PARKED_SOURCE_HUNTER_SKIP["UMC"]
    assert "6-K" in reason
    assert "substantiveness" in reason
    assert "EX-99.1" in reason
    assert "revenue" in reason
    assert "20-F" in reason
    assert "sec_edgar" in reason
    assert "403" in reason
    assert "umc.com" in reason
    assert fetch_filings_ir_allowlist("UMC") == []


def test_parked_source_hunter_skip_ldos_sp500():
    """eng-20260907-06: LDOS leftover IWB is acquisition-closing 8-K primary, not missing 10-K/10-Q."""
    assert "LDOS" in PARKED_SOURCE_HUNTER_SKIP
    reason = PARKED_SOURCE_HUNTER_SKIP["LDOS"]
    assert "2.01" in reason
    assert "8-K" in reason
    assert "EX-99.1" in reason
    assert "substantiveness" in reason
    assert "10-K/10-Q" in reason
    assert fetch_filings_ir_allowlist("LDOS") == []


def test_parked_source_hunter_skip_lh_sp500():
    """eng-20261014-01: LH leftover IWB is Item 7.01 PAMA/CMS 8-K cover, not missing 10-K/10-Q."""
    assert "LH" in PARKED_SOURCE_HUNTER_SKIP
    reason = PARKED_SOURCE_HUNTER_SKIP["LH"]
    assert "7.01" in reason
    assert "8-K" in reason
    assert "PAMA" in reason
    assert "substantiveness" in reason
    assert "10-K/10-Q" in reason
    assert fetch_filings_ir_allowlist("LH") == []


def test_parked_source_hunter_skip_lmt_sp500():
    """eng-20260907-07: LMT leftover IWB is Item 8.01 pension buy-out 8-K, not missing 10-K/10-Q."""
    assert "LMT" in PARKED_SOURCE_HUNTER_SKIP
    reason = PARKED_SOURCE_HUNTER_SKIP["LMT"]
    assert "8.01" in reason
    assert "8-K" in reason
    assert "pension" in reason
    assert "substantiveness" in reason
    assert "10-K/10-Q" in reason
    assert fetch_filings_ir_allowlist("LMT") == []


def test_parked_source_hunter_skip_nrg_sp500():
    """eng-20261112-03: NRG leftover IWB is Item 7.01 LS Power sale 8-K, not missing 10-K/10-Q."""
    assert "NRG" in PARKED_SOURCE_HUNTER_SKIP
    reason = PARKED_SOURCE_HUNTER_SKIP["NRG"]
    assert "7.01" in reason
    assert "8-K" in reason
    assert "LS Power" in reason
    assert "substantiveness" in reason
    assert "EX-99.1" in reason
    assert "10-K/10-Q" in reason
    assert "403" in reason
    assert fetch_filings_ir_allowlist("NRG") == []


def test_parked_source_hunter_skip_tsn_sp500():
    """eng-20260907-08: TSN leftover IWB is Item 8.01 segment-recast 8-K, not missing 10-K/10-Q."""
    assert "TSN" in PARKED_SOURCE_HUNTER_SKIP
    reason = PARKED_SOURCE_HUNTER_SKIP["TSN"]
    assert "8.01" in reason
    assert "8-K" in reason
    assert "segment" in reason
    assert "EX-99.1" in reason
    assert "substantiveness" in reason
    assert "10-K/10-Q" in reason
    assert fetch_filings_ir_allowlist("TSN") == []


def test_parked_source_hunter_skip_ccep_nasdaq100():
    """eng-20260917-09: CCEP leftover IWB is duplicate Investegate URLs, not missing SEC filings."""
    assert "CCEP" in PARKED_SOURCE_HUNTER_SKIP
    reason = PARKED_SOURCE_HUNTER_SKIP["CCEP"]
    assert "investegate_direct" in reason
    assert "rns-pdf" in reason
    assert "sec_edgar" in reason
    assert "20-F" in reason
    assert fetch_filings_ir_allowlist("CCEP") == []


def test_parked_source_hunter_skip_cor_sp500():
    """eng-20261102-03: COR leftover IWB is Investegate epic collision + Item 7.01 8-K, not missing 10-K/10-Q."""
    assert "COR" in PARKED_SOURCE_HUNTER_SKIP
    reason = PARKED_SOURCE_HUNTER_SKIP["COR"]
    assert "Corpus Resources" in reason
    assert "COR collision" in reason
    assert "7.01" in reason
    assert "8-K" in reason
    assert "substantiveness" in reason
    assert "10-K/10-Q" in reason
    assert "sec_edgar" in reason
    assert fetch_filings_ir_allowlist("COR") == []


def test_parked_source_hunter_skip_tri_nasdaq100():
    """eng-20260919-10: TRI leftover IWB is SEC 6-K cover HTML, not missing 40-F/interim packs."""
    assert "TRI" in PARKED_SOURCE_HUNTER_SKIP
    reason = PARKED_SOURCE_HUNTER_SKIP["TRI"]
    assert "6-K" in reason
    assert "substantiveness" in reason
    assert "trifast" in reason
    assert "40-F" in reason
    assert "sec_edgar" in reason
    assert fetch_filings_ir_allowlist("TRI") == []


def test_fetch_filings_ir_allowlist_euro_depth_andr_vi_builtins(tmp_path: Path):
    """Regression: ANDR.VI parked IWB — andritz.com financial report 2025 PDF."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("ANDR.VI", path=allowlist_path)
    assert len(rows) == 1
    assert all(row["source"] == "ir_allowlist" for row in rows)
    assert rows[0]["period"] == "annual"
    assert "andritz.com/resource/blob/" in rows[0]["url"]
    assert "annual-report-2025" in rows[0]["url"]


def test_load_ir_url_allowlist_canonicalizes_andr_vi_dead_blob_url(tmp_path: Path):
    """Dead blob/520884 URL in research_ir_urls.json maps to live financial report PDF."""
    dead = (
        "https://www.andritz.com/resource/blob/520884/andritz-annual-financial-report-2025-en.pdf"
    )
    live = _BUILTIN_IR_URLS["ANDR.VI"][0]
    path = tmp_path / "ir.json"
    path.write_text(json.dumps({"urls": {"ANDR.VI": [dead]}}), encoding="utf-8")
    mapping = load_ir_url_allowlist(path)
    assert mapping["ANDR.VI"] == [live]
    rows = fetch_filings_ir_allowlist("ANDR.VI", path=path)
    assert len(rows) == 1
    assert rows[0]["url"] == live


def test_refetch_ir_allowlist_migrates_andr_vi_dead_url(tmp_path: Path, monkeypatch):
    """Indexed unfetchable ANDR.VI IR row is rewritten to the live financial report URL."""
    dead = (
        "https://www.andritz.com/resource/blob/520884/andritz-annual-financial-report-2025-en.pdf"
    )
    live = _BUILTIN_IR_URLS["ANDR.VI"][0]
    allowlist_path = tmp_path / "ir_urls.json"
    allowlist_path.write_text(json.dumps({"urls": {"ANDR.VI": [dead]}}), encoding="utf-8")
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    (filings_dir / "filings_index.json").write_text(
        json.dumps(
            {
                "filings": [
                    {
                        "id": "ir_c31ecdd925df36ac",
                        "source": "ir_allowlist",
                        "headline": "IR allowlist document — andritz-annual-financial-report-2025-en.pdf",
                        "url": dead,
                        "period": "annual",
                        "has_body": False,
                        "unfetchable": True,
                        "unfetchable_reason": "ir_allowlist_fetch_failed",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    def fake_fetch(_row, *, ticker, company_name="", investegate_cache=None):
        return "ANDRITZ consolidated income statement revenue order intake " * 20, "pdf"

    monkeypatch.setattr(
        "value_investor.research.filings._fetch_ir_allowlist_body",
        fake_fetch,
    )
    result = refetch_ir_allowlist_filing_bodies(
        filings_dir,
        "ANDR.VI",
        max_bodies=5,
        allowlist_path=allowlist_path,
    )
    assert result["fetched"] == 1
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    row = saved["filings"][0]
    assert row["url"] == live
    assert row.get("unfetchable") is not True
    assert row["has_body"] is True


def test_parked_source_hunter_andr_vi_euro_depth_has_fetchable_ir():
    """eng-20260909-03: ANDR.VI has live andritz.com FY2025 annual-report PDF (hunter confirmed)."""
    assert "ANDR.VI" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("ANDR.VI")
    assert len(rows) == 1
    assert rows[0]["period"] == "annual"
    assert "andritz.com/resource/blob/" in rows[0]["url"]
    assert "annual-report-2025" in rows[0]["url"]


def test_fetch_filings_ir_allowlist_euro_depth_evn_vi_builtins(tmp_path: Path):
    """eng-20261121-02: EVN.VI IWB — evn.at FY2024-25 Jahresfinanzbericht + H1 2025-26 interim PDFs."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("EVN.VI", path=allowlist_path)
    assert len(rows) == 2
    assert all(row["source"] == "ir_allowlist" for row in rows)
    annual = [row for row in rows if row["period"] == "annual"]
    interim = [row for row in rows if row["period"] == "interim"]
    assert len(annual) == 1
    assert len(interim) == 1
    assert "Jahresfinanzbericht-2024-25" in annual[0]["url"]
    assert "1-HJ-2025-26" in interim[0]["url"]


def test_load_ir_url_allowlist_canonicalizes_evn_vi_dead_publications_url(tmp_path: Path):
    """Dead /en/investor-relations/publications/ URL maps to live Jahresfinanzbericht PDF."""
    dead = "https://www.evn.at/en/investor-relations/publications/"
    live = _BUILTIN_IR_URLS["EVN.VI"][0]
    path = tmp_path / "ir.json"
    path.write_text(json.dumps({"urls": {"EVN.VI": [dead]}}), encoding="utf-8")
    mapping = load_ir_url_allowlist(path)
    assert live in mapping["EVN.VI"]
    assert dead not in mapping["EVN.VI"]
    rows = fetch_filings_ir_allowlist("EVN.VI", path=path)
    annual = [row for row in rows if row["period"] == "annual"]
    assert len(annual) == 1
    assert annual[0]["url"] == live


def test_refetch_ir_allowlist_migrates_evn_vi_dead_publications_url(tmp_path: Path, monkeypatch):
    """Indexed unfetchable EVN.VI IR row is rewritten to the live Jahresfinanzbericht URL."""
    dead = "https://www.evn.at/en/investor-relations/publications/"
    live = _BUILTIN_IR_URLS["EVN.VI"][0]
    allowlist_path = tmp_path / "ir_urls.json"
    allowlist_path.write_text(json.dumps({"urls": {"EVN.VI": [dead]}}), encoding="utf-8")
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    (filings_dir / "filings_index.json").write_text(
        json.dumps(
            {
                "filings": [
                    {
                        "id": "ir_07bb52dd9c03b279",
                        "source": "ir_allowlist",
                        "headline": "IR allowlist document — publications/",
                        "url": dead,
                        "period": "other",
                        "has_body": False,
                        "unfetchable": True,
                        "unfetchable_reason": "ir_allowlist_fetch_failed",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    def fake_fetch(_row, *, ticker, company_name="", investegate_cache=None):
        return "EVN AG consolidated income statement revenue earnings " * 20, "pdf"

    monkeypatch.setattr(
        "value_investor.research.filings._fetch_ir_allowlist_body",
        fake_fetch,
    )
    result = refetch_ir_allowlist_filing_bodies(
        filings_dir,
        "EVN.VI",
        max_bodies=5,
        allowlist_path=allowlist_path,
    )
    assert result["fetched"] >= 1
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    migrated = [row for row in saved["filings"] if row.get("url") == live]
    assert migrated
    assert migrated[0].get("unfetchable") is not True
    assert migrated[0]["has_body"] is True


def test_merge_ir_allowlist_migrates_evn_vi_dead_publications_url_eng_20261123_01(
    tmp_path: Path,
):
    """eng-20261123-01: merge must canonicalize stale hub before adding live PDF rows."""
    dead = "https://www.evn.at/en/investor-relations/publications/"
    live = _BUILTIN_IR_URLS["EVN.VI"][0]
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    (filings_dir / "filings_index.json").write_text(
        json.dumps(
            {
                "filings": [
                    {
                        "id": "ir_07bb52dd9c03b279",
                        "source": "ir_allowlist",
                        "url": dead,
                        "period": "other",
                        "has_body": False,
                    }
                ],
                "summary": {"total": 1, "with_body": 0},
            }
        ),
        encoding="utf-8",
    )
    result = merge_ir_allowlist_filings("EVN.VI", filings_dir)
    assert int(result.get("migrated_urls") or 0) >= 1
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    ir_urls = [row["url"] for row in saved["filings"] if row.get("source") == "ir_allowlist"]
    assert dead not in ir_urls
    assert live in ir_urls
    assert len(ir_urls) == 2


def test_refetch_ir_allowlist_evn_vi_allowlist_removed_migrates_on_retry_eng_20261123_01(
    tmp_path: Path,
    monkeypatch,
):
    """eng-20261123-01: allowlist_removed stale hub is rewritten before body fetch."""
    dead = "https://www.evn.at/en/investor-relations/publications/"
    live = _BUILTIN_IR_URLS["EVN.VI"][0]
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    (filings_dir / "filings_index.json").write_text(
        json.dumps(
            {
                "filings": [
                    {
                        "id": "ir_07bb52dd9c03b279",
                        "source": "ir_allowlist",
                        "url": dead,
                        "period": "other",
                        "has_body": False,
                        "unfetchable": True,
                        "unfetchable_reason": "allowlist_removed",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    def fake_fetch(_row, *, ticker, company_name="", investegate_cache=None):
        return "EVN AG Jahresfinanzbericht consolidated revenue earnings " * 25, "pdf"

    monkeypatch.setattr(
        "value_investor.research.filings._fetch_ir_allowlist_body",
        fake_fetch,
    )
    result = refetch_ir_allowlist_filing_bodies(filings_dir, "EVN.VI", max_bodies=5)
    assert result["attempted"] >= 1
    assert result["fetched"] >= 1
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    assert any(row.get("url") == live and row.get("has_body") for row in saved["filings"])


def test_refetch_ir_allowlist_evn_vi_stale_dead_hub_not_allowlist_removed_eng_20261122_02(
    tmp_path: Path,
    monkeypatch,
):
    """eng-20261122-02: dead evn.at hub must migrate when live PDFs are on the allowlist (not 0/0)."""
    dead = "https://www.evn.at/en/investor-relations/publications/"
    live = _BUILTIN_IR_URLS["EVN.VI"][0]
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    (filings_dir / "filings_index.json").write_text(
        json.dumps(
            {
                "filings": [
                    {
                        "id": "ir_07bb52dd9c03b279",
                        "source": "ir_allowlist",
                        "url": dead,
                        "period": "other",
                        "has_body": False,
                    }
                ],
                "summary": {"with_body": 0, "total": 1},
            }
        ),
        encoding="utf-8",
    )

    from value_investor.research.filings import _migrate_ir_allowlist_row_url as _orig_migrate

    _pre_merge_skips = [1]

    def skip_only_pre_merge(row, ticker=""):
        if _pre_merge_skips[0] > 0:
            _pre_merge_skips[0] -= 1
            return dict(row), False
        return _orig_migrate(row, ticker)

    monkeypatch.setattr(
        "value_investor.research.filings._migrate_ir_allowlist_row_url",
        skip_only_pre_merge,
    )

    def fake_fetch(_row, *, ticker, company_name="", investegate_cache=None):
        return "EVN AG consolidated income statement revenue earnings " * 20, "pdf"

    monkeypatch.setattr(
        "value_investor.research.filings._fetch_ir_allowlist_body",
        fake_fetch,
    )
    result = refetch_ir_allowlist_filing_bodies(
        filings_dir,
        "EVN.VI",
        max_bodies=5,
    )
    assert result["attempted"] >= 1
    assert result["fetched"] >= 1
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    assert all(row.get("unfetchable_reason") != "allowlist_removed" for row in saved["filings"])
    assert any(row.get("url") == live and row.get("has_body") for row in saved["filings"])


@patch("value_investor.research.filings._fetch_ir_allowlist_body")
def test_refetch_euro_filings_primary_bodies_evn_vi_library_index_eng_20261122_02(
    mock_fetch,
    tmp_path: Path,
):
    """eng-20261122-02: euro_depth library index (dead hub + ESEF bodies) must yield IR refetch."""
    mock_fetch.return_value = (
        "EVN AG Jahresfinanzbericht consolidated revenue operating profit " * 30,
        "pdf",
    )
    dead = "https://www.evn.at/en/investor-relations/publications/"
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    bodies_dir = filings_dir / "bodies"
    bodies_dir.mkdir(parents=True)
    (filings_dir / "filings_index.json").write_text(
        json.dumps(
            {
                "filings": [
                    {
                        "id": "ir_07bb52dd9c03b279",
                        "source": "ir_allowlist",
                        "url": dead,
                        "period": "other",
                        "has_body": False,
                    },
                    {
                        "id": "1de226c8c5dad0db",
                        "source": "esef_direct",
                        "url": "https://filings.xbrl.org/529900P4JZBFEVNEAE60/2024-09-30/ESEF/AT/0/evnag-2024-09-30-0-en/reports/evnag-2024-09-30-0-en.xhtml",
                        "period": "interim",
                        "has_body": True,
                        "body_path": str(bodies_dir / "1de226c8c5dad0db.txt"),
                    },
                ],
                "summary": {"total": 2, "with_body": 1},
            }
        ),
        encoding="utf-8",
    )
    (bodies_dir / "1de226c8c5dad0db.txt").write_text("esef " * 500, encoding="utf-8")

    from value_investor.research.filings import refetch_euro_filings_primary_bodies

    result = refetch_euro_filings_primary_bodies(
        filings_dir,
        ticker="EVN.VI",
        company_name="EVN AG",
        max_bodies=5,
    )
    ir = result.get("ir_allowlist") or {}
    assert int(ir.get("attempted") or 0) >= 1
    assert int(result.get("fetched") or 0) >= 1
    payload = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    annual = [row for row in payload["filings"] if row.get("period") == "annual"]
    assert annual and annual[0].get("has_body")


def test_refetch_ir_allowlist_evn_vi_stale_allowlist_removed_on_live_pdfs_eng_20261125_02(
    tmp_path: Path,
    monkeypatch,
):
    """eng-20261125-02: live evn.at getmedia rows must refetch after stale allowlist_removed."""
    annual = _BUILTIN_IR_URLS["EVN.VI"][0]
    interim = _BUILTIN_IR_URLS["EVN.VI"][1]
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    (filings_dir / "bodies").mkdir(parents=True)
    (filings_dir / "filings_index.json").write_text(
        json.dumps(
            {
                "filings": [
                    {
                        "id": "ir_dead_annual",
                        "source": "ir_allowlist",
                        "url": annual,
                        "period": "annual",
                        "has_body": False,
                        "unfetchable": True,
                        "unfetchable_reason": "allowlist_removed",
                    },
                    {
                        "id": "ir_dead_interim",
                        "source": "ir_allowlist",
                        "url": interim,
                        "period": "interim",
                        "has_body": False,
                        "unfetchable": True,
                        "unfetchable_reason": "allowlist_removed",
                    },
                ],
                "summary": {"total": 2, "with_body": 0},
            }
        ),
        encoding="utf-8",
    )

    def fake_fetch(_row, *, ticker, company_name="", investegate_cache=None):
        return "EVN AG Jahresfinanzbericht consolidated revenue earnings " * 30, "pdf"

    monkeypatch.setattr(
        "value_investor.research.filings._fetch_ir_allowlist_body",
        fake_fetch,
    )
    result = refetch_ir_allowlist_filing_bodies(filings_dir, "EVN.VI", max_bodies=5)
    assert result["attempted"] >= 2
    assert int(result.get("skipped_unfetchable") or 0) == 0
    assert int(result.get("retry_cleared") or 0) >= 2
    assert result.get("note") != "no missing IR allowlist bodies"
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    ir_rows = [row for row in saved["filings"] if row.get("source") == "ir_allowlist"]
    assert len(ir_rows) >= 2
    assert all(row.get("unfetchable") is not True for row in ir_rows)
    assert any(row.get("has_body") for row in ir_rows)


def test_parked_source_hunter_evn_vi_euro_depth_has_fetchable_ir():
    """eng-20261121-02: EVN.VI evn.at statutory PDFs fetch and validate (hunter confirmed)."""
    assert "EVN.VI" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("EVN.VI")
    assert len(rows) == 2
    annual = [row for row in rows if row["period"] == "annual"]
    interim = [row for row in rows if row["period"] == "interim"]
    assert len(annual) == 1
    assert len(interim) == 1
    annual_body = _live_fetch_filing_body(annual[0]["url"])
    assert len(annual_body) >= 10000
    valid, reason = _validate_ir_allowlist_body_content(annual[0], annual_body, ticker="EVN.VI")
    assert valid, reason


def test_parked_source_hunter_cai_vi_atx_has_fetchable_ir():
    """eng-20261021-08: CAI.VI caimmo.com FY2025 annual + H1 2026 interim PDFs fetch and validate."""
    assert "CAI.VI" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("CAI.VI")
    assert len(rows) == 2
    annual = [row for row in rows if row["period"] == "annual"]
    interim = [row for row in rows if row["period"] == "interim"]
    assert len(annual) == 1
    assert len(interim) == 1
    assert "CAImmo-Annual-Report-2025-final.pdf" in annual[0]["url"]
    assert "CAImmo-Interim-Financial-Report-as-at-30-June-2026.pdf" in interim[0]["url"]
    annual_body = _live_fetch_filing_body(annual[0]["url"])
    assert len(annual_body) >= 50000
    valid, reason = _validate_ir_allowlist_body_content(annual[0], annual_body, ticker="CAI.VI")
    assert valid, reason
    interim_body = _live_fetch_filing_body(interim[0]["url"])
    assert len(interim_body) >= 10000
    valid, reason = _validate_ir_allowlist_body_content(interim[0], interim_body, ticker="CAI.VI")
    assert valid, reason


def test_parked_source_hunter_ackb_br_euro_depth_has_fetchable_ir():
    """eng-20260909-02: ACKB.BR has avh.be FY2025 annual + VFB H1 2025 regulated PDFs."""
    assert "ACKB.BR" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("ACKB.BR")
    assert len(rows) == 2
    urls = [row["url"] for row in rows]
    assert any("avh.be" in url and "annualreport" in url for url in urls)
    assert any("vfb.be" in url and "halfjaar" in url for url in urls)
    assert {row["period"] for row in rows} == {"annual", "interim"}


def test_parked_source_hunter_apam_as_euro_depth_has_fetchable_ir():
    """eng-20260909-05: APAM.AS has live aperam.com FY2025 annual report PDF (hunter confirmed)."""
    assert "APAM.AS" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("APAM.AS")
    assert len(rows) == 1
    assert rows[0]["period"] == "annual"
    assert "aperam.com" in rows[0]["url"]
    assert "AnnualReport_2025" in rows[0]["url"]


def test_parked_source_hunter_adyen_as_euro_depth_has_fetchable_ir():
    """eng-20261002-02: ADYEN.AS brand.adyen.com FY2024/FY2025 + H1 2026 statutory PDFs (hunter confirmed)."""
    assert "ADYEN.AS" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("ADYEN.AS")
    assert len(rows) == 3
    urls = [row["url"] for row in rows]
    assert all("brand.adyen.com/api/asset" in url for url in urls)
    assert sum(1 for row in rows if row["period"] == "annual") == 2
    assert sum(1 for row in rows if row["period"] == "interim") == 1


def test_parked_source_hunter_assa_b_st_euro_depth_has_fetchable_ir():
    """eng-20260909-06: ASSA-B.ST has live assaabloy.com FY2025 annual report PDF (hunter confirmed)."""
    assert "ASSA-B.ST" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("ASSA-B.ST")
    assert len(rows) == 1
    assert rows[0]["period"] == "annual"
    assert "assaabloy.com" in rows[0]["url"]
    assert "annual-reports/2025" in rows[0]["url"]


def test_parked_source_hunter_bas_de_euro_depth_has_fetchable_ir():
    """eng-20260909-08: BAS.DE has live report.basf.com FY2025 annual report PDF."""
    assert "BAS.DE" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("BAS.DE")
    assert len(rows) == 1
    assert rows[0]["period"] == "annual"
    assert "report.basf.com" in rows[0]["url"]
    assert "basf-ar25.pdf" in rows[0]["url"]


def test_parked_source_hunter_essity_b_st_euro_depth_has_fetchable_ir():
    """eng-20260910-04: ESSITY-B.ST has live essity.com FY2025 annual report PDF."""
    assert "ESSITY-B.ST" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("ESSITY-B.ST")
    assert len(rows) == 1
    assert rows[0]["period"] == "annual"
    assert "essity.com" in rows[0]["url"]
    assert "Annual-Report-2025" in rows[0]["url"]


def test_parked_source_hunter_nibe_b_st_omxs30_has_fetchable_ir():
    """eng-20261021-09: NIBE-B.ST nibegroup.com FY2025 annual + Q4 year-end PDFs (hunter confirmed)."""
    assert "NIBE-B.ST" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("NIBE-B.ST")
    assert len(rows) == 2
    by_url = {row["url"]: row for row in rows}
    annual_url = (
        "https://www.nibegroup.com/download/18.6de1034419d7225b18639e/"
        "1776148811225/GB-W-AR25-NIBE.pdf"
    )
    yearend_url = (
        "https://www.nibegroup.com/download/18.7a7a546d19c4da3cab34/1770881343351/12-2-GB-Q4-25.pdf"
    )
    assert annual_url in by_url
    assert yearend_url in by_url
    assert by_url[annual_url]["period"] == "annual"
    assert by_url[yearend_url]["period"] == "other"
    assert fetch_filing_body(annual_url) is not None
    assert fetch_filing_body(yearend_url) is not None


def test_parked_source_hunter_lifco_b_st_omxs30_has_fetchable_ir():
    """eng-20261026-04: LIFCO-B.ST network.s-z.se FY2025 annual PDF (hunter confirmed)."""
    assert "LIFCO-B.ST" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("LIFCO-B.ST")
    assert len(rows) == 1
    assert rows[0]["period"] == "annual"
    assert "network.s-z.se" in rows[0]["url"]
    assert "Lifco-annual-report-2025.pdf" in rows[0]["url"]
    body = fetch_filing_body(rows[0]["url"])
    assert body
    assert len(body) >= 50000


def test_parked_source_hunter_vow3_de_dax_has_fetchable_ir():
    """eng-20261017-03: VOW3.DE volkswagen-group.com FY2025 annual + 9M interim PDFs."""
    assert "VOW3.DE" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("VOW3.DE")
    assert len(rows) == 2
    annual = [row for row in rows if row["period"] == "annual"]
    interim = [row for row in rows if row["period"] == "interim"]
    assert len(annual) == 1
    assert len(interim) == 1
    assert "annual-report-2025-3212" in annual[0]["url"]
    body = _live_fetch_filing_body(annual[0]["url"])
    assert body
    assert len(body) >= 50000
    valid, reason = _validate_ir_allowlist_body_content(annual[0], body, ticker="VOW3.DE")
    assert valid, reason


def test_parked_source_hunter_dte_de_euro_depth_has_fetchable_ir():
    """eng-20260910-02: DTE.DE has live report.telekom.com FY2025 entire annual report PDF."""
    assert "DTE.DE" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("DTE.DE")
    assert len(rows) == 1
    assert rows[0]["period"] == "annual"
    assert "report.telekom.com" in rows[0]["url"]
    assert "entire-dtag-ar25.pdf" in rows[0]["url"]


def test_parked_source_hunter_dhl_de_dax_has_fetchable_ir():
    """eng-20261017-04: DHL.DE reporting-hub FY2025 annual report PDF fetches and validates."""
    assert "DHL.DE" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("DHL.DE")
    annual = [row for row in rows if row["period"] == "annual"]
    assert len(annual) == 1
    assert "DHL-Group-2025-Annual-Report.pdf" in annual[0]["url"]
    # reporting-hub.group.dhl.com occasionally returns empty body in CI — retry then skip.
    body = _live_fetch_filing_body(annual[0]["url"])
    assert len(body) >= 50000
    valid, reason = _validate_ir_allowlist_body_content(annual[0], body, ticker="DHL.DE")
    assert valid, reason


def test_parked_source_hunter_sie_de_dax_has_fetchable_ir():
    """eng-20261021-04: SIE.DE EQS FY2025 annual + Q1 FY2026 earnings PDFs fetch and validate."""
    assert "SIE.DE" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("SIE.DE")
    assert len(rows) == 2
    annual = [row for row in rows if row["period"] == "annual"]
    interim = [row for row in rows if row["period"] == "interim"]
    assert len(annual) == 1
    assert len(interim) == 1
    assert "DE0007236101-JA-2024-EQ-E-00.pdf" in annual[0]["url"]
    assert "DE0007236101-Q1-2025-EQ-E-00.pdf" in interim[0]["url"]
    annual_body = _live_fetch_filing_body(annual[0]["url"])
    assert len(annual_body) >= 50000
    valid, reason = _validate_ir_allowlist_body_content(annual[0], annual_body, ticker="SIE.DE")
    assert valid, reason
    interim_body = _live_fetch_filing_body(interim[0]["url"])
    valid, reason = _validate_ir_allowlist_body_content(interim[0], interim_body, ticker="SIE.DE")
    assert valid, reason


def test_parked_source_hunter_ifx_de_euro_depth_has_fetchable_ir():
    """eng-20261201-01: IFX.DE FY2025 annual + EQS half-year statutory PDF (text extracts)."""
    assert "IFX.DE" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("IFX.DE")
    assert len(rows) == 2
    annual = [row for row in rows if row["period"] == "annual"]
    interim = [row for row in rows if row["period"] == "interim"]
    assert len(annual) == 1
    assert len(interim) == 1
    assert "2025-annual-report-v01-00-en.pdf" in annual[0]["url"]
    assert "DE0006231004-Q2-2025-EQ-E-00.pdf" in interim[0]["url"]
    annual_body = _live_fetch_filing_body(annual[0]["url"], min_len=50000)
    valid, reason = _validate_ir_allowlist_body_content(annual[0], annual_body, ticker="IFX.DE")
    assert valid, reason
    interim_body = _live_fetch_filing_body(interim[0]["url"], min_len=20000)
    valid, reason = _validate_ir_allowlist_body_content(interim[0], interim_body, ticker="IFX.DE")
    assert valid, reason


@patch("value_investor.research.filings.fetch_filing_body")
def test_refetch_euro_filings_primary_bodies_ifx_de_merges_allowlist(mock_fetch, tmp_path: Path):
    """eng-20261201-01: euro primary refetch merges IFX.DE H1 allowlist rows into index."""
    from value_investor.research.filings import refetch_euro_filings_primary_bodies

    def _mock_body(url: str | None, **_kwargs):
        slug = (url or "").rsplit("/", 1)[-1]
        return (
            f"Infineon Technologies AG {slug} consolidated revenue operating result "
            "segment result cash flows from operating activities free cash flow " * 40
        )

    mock_fetch.side_effect = _mock_body
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    (filings_dir / "filings_index.json").write_text(
        json.dumps({"filings": [], "summary": {"with_body": 0, "total": 0}}),
        encoding="utf-8",
    )
    result = refetch_euro_filings_primary_bodies(
        filings_dir,
        ticker="IFX.DE",
        company_name="Infineon Technologies AG",
        max_bodies=5,
    )
    payload = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    assert int(result["with_body_after"]) >= 2
    assert int(payload["summary"]["with_body"]) >= 2
    assert int(result["ir_allowlist"]["allowlist_count"]) == 2


@patch("value_investor.research.filings.fetch_filing_body")
def test_refetch_ir_allowlist_ifx_de_thin_pack_merges_h1_rows_eng_20261203_02(
    mock_fetch, tmp_path: Path
):
    """eng-20261203-02: bodied FY-only index must merge missing H1 allowlist rows and refetch."""
    from value_investor.research.filings import refetch_ir_allowlist_filing_bodies

    def _mock_body(url: str | None, **_kwargs):
        slug = (url or "").rsplit("/", 1)[-1]
        return f"Infineon Technologies AG {slug} revenue operating result cash flow " * 45

    mock_fetch.side_effect = _mock_body
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    annual_url = (
        "https://www.infineon.com/assets/row/public/documents/corporate/investors/"
        "annual-reports/2025/2025-annual-report-v01-00-en.pdf"
    )
    (filings_dir / "filings_index.json").write_text(
        json.dumps(
            {
                "filings": [
                    {
                        "id": "ir_945c81dcbcf5056b",
                        "source": "ir_allowlist",
                        "url": annual_url,
                        "period": "annual",
                        "has_body": True,
                    }
                ],
                "summary": {"total": 1, "with_body": 1, "annual": 1, "interim": 0},
            }
        ),
        encoding="utf-8",
    )
    result = refetch_ir_allowlist_filing_bodies(
        filings_dir,
        "IFX.DE",
        company_name="Infineon Technologies AG",
        max_bodies=5,
    )
    payload = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    assert int(result["merge"]["added"]) >= 1
    assert int(result["attempted"]) >= 1
    assert int(result["fetched"]) >= 1
    assert int(payload["summary"]["with_body"]) >= 2
    assert int(payload["summary"]["interim"]) >= 1


def test_parked_source_hunter_bnr_de_dax_has_fetchable_ir_eng_20261113_04():
    """eng-20261113-04: BNR.DE e-spirit FY2024 annual + H1 2025 half-year PDFs fetch and validate."""
    assert "BNR.DE" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("BNR.DE")
    assert len(rows) == 2
    annual = [row for row in rows if row["period"] == "annual"]
    interim = [row for row in rows if row["period"] == "interim"]
    assert len(annual) == 1
    assert len(interim) == 1
    assert "annual-report-2024" in annual[0]["url"]
    assert "half-year-financial-report-2025" in interim[0]["url"]
    annual_body = fetch_filing_body(annual[0]["url"])
    assert annual_body and len(annual_body) >= 50000
    valid, reason = _validate_ir_allowlist_body_content(annual[0], annual_body, ticker="BNR.DE")
    assert valid, reason
    interim_body = fetch_filing_body(interim[0]["url"])
    assert interim_body and len(interim_body) >= 40000
    valid_i, reason_i = _validate_ir_allowlist_body_content(
        interim[0], interim_body, ticker="BNR.DE"
    )
    assert valid_i, reason_i


def test_parked_source_hunter_mtx_de_dax_has_fetchable_ir_eng_20261113_01():
    """eng-20261113-01: MTX.DE mtu.de FY2025 annual + H1-2025 interim PDFs fetch and validate."""
    assert "MTX.DE" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("MTX.DE")
    assert len(rows) == 2
    annual = [row for row in rows if row["period"] == "annual"]
    interim = [row for row in rows if row["period"] == "interim"]
    assert len(annual) == 1
    assert len(interim) == 1
    assert "MTUAeroEnginesAG_AnnualReport_2025" in annual[0]["url"]
    assert "2025_H1_Finanzbericht2025_EN" in interim[0]["url"]
    annual_body = fetch_filing_body(annual[0]["url"])
    assert annual_body
    assert len(annual_body) >= 50000
    valid, reason = _validate_ir_allowlist_body_content(annual[0], annual_body, ticker="MTX.DE")
    assert valid, reason
    interim_body = fetch_filing_body(interim[0]["url"])
    assert interim_body
    assert len(interim_body) >= 50000
    valid, reason = _validate_ir_allowlist_body_content(interim[0], interim_body, ticker="MTX.DE")
    assert valid, reason


def test_parked_source_hunter_inw_mi_ftse_mib_has_fetchable_ir():
    """eng-20261017-06: INW.MI inwit.it FY2025 integrated + H1/Q3-2025 interim PDFs fetch and validate."""
    assert "INW.MI" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("INW.MI")
    assert len(rows) == 3
    annual = [row for row in rows if row["period"] == "annual"]
    assert len(annual) == 1
    assert "inwit.it" in annual[0]["url"]
    body = fetch_filing_body(annual[0]["url"])
    assert body
    assert len(body) >= 50000
    valid, reason = _validate_ir_allowlist_body_content(annual[0], body, ticker="INW.MI")
    assert valid, reason
    interim = [row for row in rows if row["period"] == "interim"]
    assert len(interim) == 2
    body_i = fetch_filing_body(interim[0]["url"])
    assert body_i
    assert len(body_i) >= 40000
    valid_i, reason_i = _validate_ir_allowlist_body_content(interim[0], body_i, ticker="INW.MI")
    assert valid_i, reason_i


def test_parked_source_hunter_monc_mi_ftse_mib_has_fetchable_ir():
    """eng-20261017-07: MONC.MI Contentstack FY2025 + H1-2025 press-release PDFs fetch and validate."""
    assert "MONC.MI" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("MONC.MI")
    assert len(rows) == 3
    annual = [row for row in rows if row["period"] == "annual"]
    assert len(annual) == 1
    assert "contentstack.com" in annual[0]["url"]
    body = _live_fetch_filing_body(annual[0]["url"])
    assert body
    assert len(body) >= 40000
    valid, reason = _validate_ir_allowlist_body_content(annual[0], body, ticker="MONC.MI")
    assert valid, reason
    interim = [row for row in rows if row["period"] == "interim"]
    assert len(interim) == 2
    h1 = next(row for row in interim if "h1-2025" in row["url"])
    body_h1 = fetch_filing_body(h1["url"])
    assert body_h1
    assert len(body_h1) >= 25000
    valid_h1, reason_h1 = _validate_ir_allowlist_body_content(h1, body_h1, ticker="MONC.MI")
    assert valid_h1, reason_h1


def test_parked_source_hunter_uni_mi_ftse_mib_has_fetchable_ir():
    """eng-20261017-08: UNI.MI unipol.com FY2025 + H1-2025 statutory PDFs fetch and validate."""
    assert "UNI.MI" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("UNI.MI")
    assert len(rows) == 2
    annual = [row for row in rows if row["period"] == "annual"]
    assert len(annual) == 1
    assert "unipol.com" in annual[0]["url"]
    body = _live_fetch_filing_body(annual[0]["url"])
    assert body
    assert len(body) >= 50000
    valid, reason = _validate_ir_allowlist_body_content(annual[0], body, ticker="UNI.MI")
    assert valid, reason
    interim = [row for row in rows if row["period"] == "interim"]
    assert len(interim) == 1
    body_i = fetch_filing_body(interim[0]["url"])
    assert body_i
    assert len(body_i) >= 40000
    valid_i, reason_i = _validate_ir_allowlist_body_content(interim[0], body_i, ticker="UNI.MI")
    assert valid_i, reason_i


def test_parked_source_hunter_ltmc_mi_ftse_mib_has_fetchable_ir():
    """eng-20261017-09: LTMC.MI lottomaticagroup.com FY2025 annual + H1 results PDFs fetch and validate."""
    assert "LTMC.MI" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("LTMC.MI")
    assert len(rows) == 2
    annual = [row for row in rows if row["period"] == "annual"]
    assert len(annual) == 1
    assert "lottomaticagroup.com" in annual[0]["url"]
    assert "Lottomatica-Annual-Report-2025-ENG.pdf" in annual[0]["url"]
    body = _live_fetch_filing_body(annual[0]["url"])
    assert body
    assert len(body) >= 50000
    valid, reason = _validate_ir_allowlist_body_content(annual[0], body, ticker="LTMC.MI")
    assert valid, reason
    interim = [row for row in rows if row["period"] == "interim"]
    assert len(interim) == 1
    body_i = fetch_filing_body(interim[0]["url"])
    assert body_i
    assert len(body_i) >= 25000
    valid_i, reason_i = _validate_ir_allowlist_body_content(interim[0], body_i, ticker="LTMC.MI")
    assert valid_i, reason_i


def test_parked_source_hunter_ig_mi_ftse_mib_has_fetchable_ir():
    """eng-20261101-06: IG.MI italgas.it FY2025 integrated + H1-2025 interim PDFs fetch and validate."""
    assert "IG.MI" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("IG.MI")
    assert len(rows) == 2
    annual = [row for row in rows if row["period"] == "annual"]
    assert len(annual) == 1
    assert "italgas.it" in annual[0]["url"]
    body = _live_fetch_filing_body(annual[0]["url"])
    assert body
    assert len(body) >= 50000
    valid, reason = _validate_ir_allowlist_body_content(annual[0], body, ticker="IG.MI")
    assert valid, reason
    interim = [row for row in rows if row["period"] == "interim"]
    assert len(interim) == 1
    body_i = fetch_filing_body(interim[0]["url"])
    assert body_i
    assert len(body_i) >= 40000
    valid_i, reason_i = _validate_ir_allowlist_body_content(interim[0], body_i, ticker="IG.MI")
    assert valid_i, reason_i


def test_parked_source_hunter_fct_mi_ftse_mib_has_fetchable_ir():
    """eng-20261017-05: FCT.MI dam.fincantieri.com FY2025 annual PDF fetches and validates."""
    assert "FCT.MI" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("FCT.MI")
    annual = [row for row in rows if row["period"] == "annual"]
    assert len(annual) == 1
    assert "dam.fincantieri.com" in annual[0]["url"]
    assert "Annual%20report%202025" in annual[0]["url"]
    body = _live_fetch_filing_body(annual[0]["url"])
    assert body
    assert len(body) >= 50000
    valid, reason = _validate_ir_allowlist_body_content(annual[0], body, ticker="FCT.MI")
    assert valid, reason


def test_fetch_filings_ir_allowlist_ftse_mib_azm_mi_builtins_eng_20261107_02(
    tmp_path: Path,
):
    """eng-20261225-01: AZM.MI (Azimut Holding) — backend.azimut.it FY2025 annual + H1 interim PDFs."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("AZM.MI", path=allowlist_path)
    assert len(rows) == 2
    assert all(row["source"] == "ir_allowlist" for row in rows)
    assert {row["period"] for row in rows} == {"annual", "interim"}
    annual = next(row for row in rows if row["period"] == "annual")
    interim = next(row for row in rows if row["period"] == "interim")
    assert "backend.azimut.it" in annual["url"]
    assert "annual-report-31-12-2025" in annual["url"]
    assert "backend.azimut.it" in interim["url"]
    assert "Consolidated%20interim%20financial%20report" in interim["url"]
    assert "AZM.MI" in _BUILTIN_IR_URLS


def test_fetch_filings_ir_allowlist_ftse_mib_tit_mi_builtins_eng_20261127_01(
    tmp_path: Path,
):
    """eng-20261127-01 / eng-20261130-01: TIT.MI annual, H1 semestrale, and 9M financial information."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("TIT.MI", path=allowlist_path)
    assert len(rows) == 3
    assert all(row["source"] == "ir_allowlist" for row in rows)
    assert {row["period"] for row in rows} == {"annual", "interim"}
    annual = next(row for row in rows if row["period"] == "annual")
    semestrale = next(row for row in rows if "Semestrale" in row["url"])
    nine_month = next(row for row in rows if "September" in row["url"])
    assert "Annual%20report%202025.pdf" in annual["url"]
    assert semestrale["period"] == "interim"
    assert nine_month["period"] == "interim"
    assert "TIT.MI" in _BUILTIN_IR_URLS


def test_parked_source_hunter_azm_mi_ftse_mib_has_fetchable_ir():
    """eng-20261225-01: AZM.MI backend.azimut.it FY2025 annual + H1-2025 interim PDFs."""
    assert "AZM.MI" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("AZM.MI")
    assert len(rows) == 2
    annual = [row for row in rows if row["period"] == "annual"]
    interim = [row for row in rows if row["period"] == "interim"]
    assert len(annual) == 1
    assert len(interim) == 1
    body = _live_fetch_filing_body(annual[0]["url"])
    assert body
    assert len(body) >= 50000
    assert "AZIMUT HOLDING" in body.upper()
    assert "ASSICURAZIONI GENERALI" not in body.upper()
    valid, reason = _validate_ir_allowlist_body_content(annual[0], body, ticker="AZM.MI")
    assert valid, reason
    body_i = fetch_filing_body(interim[0]["url"])
    assert body_i
    assert len(body_i) >= 35000
    assert "Azimut Holding" in body_i
    assert "Generali Group" not in body_i
    valid_i, reason_i = _validate_ir_allowlist_body_content(interim[0], body_i, ticker="AZM.MI")
    assert valid_i, reason_i


def test_azm_mi_ir_allowlist_rejects_generali_body_text():
    """AZM.MI is Azimut Holding (ftse_mib screen), not Assicurazioni Generali (G.MI)."""
    from value_investor.research.filings import _ESEF_ENTITY_SEARCH_ALIASES

    rows = fetch_filings_ir_allowlist("AZM.MI")
    assert rows
    assert "Azimut Holding" in _ESEF_ENTITY_SEARCH_ALIASES["AZM.MI"][0]
    generali_body = (
        "ANNUAL INTEGRATED REPORT AND CONSOLIDATED FINANCIAL STATEMENTS 2025 "
        "Assicurazioni Generali S.p.A. Generali Group consolidated financial statements "
        + ("revenues operating profit net result " * 200)
    )
    valid, reason = _validate_ir_allowlist_body_content(rows[0], generali_body, ticker="AZM.MI")
    assert not valid
    assert reason != "ok"


def test_parked_source_hunter_tit_mi_ftse_mib_has_fetchable_ir():
    """eng-20261127-01 / eng-20261130-01: TIT.MI annual, H1 semestrale, and 9M PDFs fetch and validate."""
    assert "TIT.MI" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("TIT.MI")
    assert len(rows) == 3
    annual = [row for row in rows if row["period"] == "annual"]
    semestrale = [row for row in rows if "Semestrale" in row["url"]]
    nine_month = [row for row in rows if "September" in row["url"]]
    assert len(annual) == 1
    assert len(semestrale) == 1 and semestrale[0]["period"] == "interim"
    assert len(nine_month) == 1 and nine_month[0]["period"] == "interim"
    body = _live_fetch_filing_body(annual[0]["url"])
    assert body
    assert len(body) >= 50000
    assert "TIM" in body.upper()
    valid, reason = _validate_ir_allowlist_body_content(annual[0], body, ticker="TIT.MI")
    assert valid, reason
    body_i = fetch_filing_body(semestrale[0]["url"])
    assert body_i
    assert len(body_i) >= 35000
    valid_i, reason_i = _validate_ir_allowlist_body_content(semestrale[0], body_i, ticker="TIT.MI")
    assert valid_i, reason_i
    body_9 = fetch_filing_body(nine_month[0]["url"])
    assert body_9
    assert len(body_9) >= 20000
    assert "SEPTEMBER" in body_9.upper()
    valid_9, reason_9 = _validate_ir_allowlist_body_content(nine_month[0], body_9, ticker="TIT.MI")
    assert valid_9, reason_9


def test_parked_source_hunter_krx_ir_euro_depth_has_fetchable_ir():
    """eng-20261019-02: KRX.IR has live Kingspan FY2025 statutory annual + H1 2026 interim PDFs."""
    assert "KRX.IR" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("KRX.IR")
    assert len(rows) == 2
    annual = [row for row in rows if row["period"] == "annual"]
    interim = [row for row in rows if row["period"] == "interim"]
    assert len(annual) == 1
    assert len(interim) == 1
    body, source = _fetch_ir_allowlist_body(annual[0], ticker="KRX.IR")
    assert body and source
    assert len(body) >= 50000
    valid, reason = _validate_ir_allowlist_body_content(annual[0], body, ticker="KRX.IR")
    assert valid, reason


def test_parked_source_hunter_gl9_ir_iseq20_has_fetchable_ir():
    """eng-20261022-01: GL9.IR has live glanbia.com FY2025 annual report + HY26 results PDFs."""
    assert "GL9.IR" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("GL9.IR")
    assert len(rows) == 2
    annual = [row for row in rows if row["period"] == "annual"]
    interim = [row for row in rows if row["period"] == "interim"]
    assert len(annual) == 1
    assert len(interim) == 1
    assert "Glanbia-Annual-Report-2025.pdf" in annual[0]["url"]
    assert "Glanbia-HY26-Results.pdf" in interim[0]["url"]
    body, source = _fetch_ir_allowlist_body(annual[0], ticker="GL9.IR")
    assert body and source
    assert len(body) >= 50000
    valid, reason = _validate_ir_allowlist_body_content(annual[0], body, ticker="GL9.IR")
    assert valid, reason
    interim_body, interim_source = _fetch_ir_allowlist_body(interim[0], ticker="GL9.IR")
    assert interim_body and interim_source
    valid_i, reason_i = _validate_ir_allowlist_body_content(
        interim[0], interim_body, ticker="GL9.IR"
    )
    assert valid_i, reason_i


def test_parked_source_hunter_jmt_ls_euro_depth_has_fetchable_ir():
    """eng-20260911-02: JMT.LS has live reports.jeronimomartins.com FY2025 entire annual PDF."""
    assert "JMT.LS" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("JMT.LS")
    assert len(rows) == 1
    assert rows[0]["period"] == "annual"
    assert "reports.jeronimomartins.com" in rows[0]["url"]
    assert "entire-jeronimomartins-ar25.pdf" in rows[0]["url"]
    body = _live_fetch_filing_body(rows[0]["url"])
    assert body
    assert len(body) >= 50000


def test_parked_source_hunter_galp_ls_psi20_has_fetchable_ir():
    """eng-20261004-01: GALP.LS has live galp.com/corp FY25 results + 1Q/2Q26 interim report PDFs."""
    assert "GALP.LS" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("GALP.LS")
    assert len(rows) == 3
    interim = [row for row in rows if row["period"] == "interim"]
    assert len(interim) == 2
    body = _live_fetch_filing_body(interim[0]["url"])
    assert body
    assert len(body) >= 50000


def test_parked_source_hunter_rep_mc_ibex35_has_fetchable_ir():
    """eng-20261013-05: REP.MC has live repsol.com FY2025 annual + H1/2Q26 interim statutory PDFs."""
    assert "REP.MC" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("REP.MC")
    assert len(rows) == 3
    annual = [row for row in rows if row["period"] == "annual"]
    assert len(annual) == 1
    body = _live_fetch_filing_body(annual[0]["url"])
    assert body
    assert len(body) >= 50000


def test_parked_source_hunter_log_mc_ibex35_has_fetchable_ir():
    """eng-20261113-05: LOG.MC has live logista.com FY26 consolidated + H1 interim statutory PDFs."""
    assert "LOG.MC" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("LOG.MC")
    assert len(rows) == 2
    annual = [row for row in rows if row["period"] == "annual"]
    assert len(annual) == 1
    body = _live_fetch_filing_body(annual[0]["url"])
    assert body
    assert len(body) >= 50000
    interim = [row for row in rows if row["period"] == "interim"]
    assert len(interim) == 1
    body = fetch_filing_body(interim[0]["url"])
    assert body
    assert len(body) >= 30000


def test_fetch_filings_ir_allowlist_ftse_smallcap_boot_l_builtins(tmp_path: Path):
    """Regression: BOOT.L parked IWB — henryboot.co.uk FY2025/2024/2023 AR + H1/prelim statutory PDFs."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("BOOT.L", path=allowlist_path)
    assert len(rows) == 3
    assert all(row["source"] == "ir_allowlist" for row in rows)
    urls = [row["url"] for row in rows]
    assert any("32783-henry-boot-ar2025-interactive.pdf" in url for url in urls)
    assert any("32326-henry-boot-ar2024-web.pdf" in url for url in urls)
    assert any("interim-results-25_main.pdf" in url for url in urls)
    assert sum(1 for row in rows if row["period"] == "interim") == 1


def test_parked_source_hunter_boot_l_ftse_smallcap_has_fetchable_ir():
    """eng-20260911-03: BOOT.L has live henryboot.co.uk FY2025 AR + H1/prelim statutory PDFs."""
    assert "BOOT.L" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("BOOT.L")
    assert len(rows) == 3
    urls = [row["url"] for row in rows]
    assert all("henryboot.co.uk" in url for url in urls)
    assert any("32783-henry-boot-ar2025-interactive.pdf" in url for url in urls)
    body = _live_fetch_filing_body(urls[0])
    assert body
    assert len(body) >= 50000


def test_fetch_filings_ir_allowlist_ftse_smallcap_mer_l_builtins(tmp_path: Path):
    """Regression: MER.L parked IWB — mearsgroup.co.uk FY2025/2024 AR + H1 statutory PDFs."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("MER.L", path=allowlist_path)
    assert len(rows) == 3
    assert all(row["source"] == "ir_allowlist" for row in rows)
    urls = [row["url"] for row in rows]
    assert any("mears-group-plc-annual-report-and-accounts-2025.pdf" in url for url in urls)
    assert any("mears-group-plc-annual-report-and-accounts-20242.pdf" in url for url in urls)
    assert any("mears-group-plc-half-year-results-2025.pdf" in url for url in urls)
    assert sum(1 for row in rows if row["period"] == "interim") == 1


def _first_fetchable_allowlist_body(
    urls: list[str], *, min_len: int = 50_000, attempts: int = 3
) -> str:
    """Try each IR URL — host/CDN ordering is not stable across CI runs.

    Retry the full URL list a few times: Sucuri/CDN occasionally returns empty
    bodies under CI load (CLIG.L flake on #1180).
    """
    last_urls = list(urls)
    for attempt in range(max(1, int(attempts))):
        for url in last_urls:
            body = fetch_filing_body(url)
            if body and len(body) >= min_len:
                return body
        if attempt + 1 < max(1, int(attempts)):
            time.sleep(1.5 * (attempt + 1))
    pytest.fail(f"No allowlist URL returned body>={min_len}: {last_urls}")


def test_parked_source_hunter_mer_l_ftse_smallcap_has_fetchable_ir():
    """eng-20260911-04: MER.L has live mearsgroup.co.uk FY2025/2024 AR + H1 statutory PDFs."""
    assert "MER.L" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("MER.L")
    assert len(rows) == 3
    urls = [row["url"] for row in rows]
    assert all("mearsgroup.co.uk" in url for url in urls)
    assert any("annual-report-and-accounts-2025.pdf" in url for url in urls)
    _first_fetchable_allowlist_body(urls)


def test_fetch_filings_ir_allowlist_ftse_smallcap_tpt_l_builtins(tmp_path: Path):
    """Regression: TPT.L parked IWB — toppsgroup.com FY2025/2024 AR + H1 statutory PDFs."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("TPT.L", path=allowlist_path)
    assert len(rows) == 3
    assert all(row["source"] == "ir_allowlist" for row in rows)
    urls = [row["url"] for row in rows]
    assert any("topps-group-annual-report-2025.pdf" in url for url in urls)
    assert any("topps-tiles-ar2024-web.pdf" in url for url in urls)
    assert any("2025-interims.pdf" in url for url in urls)
    assert sum(1 for row in rows if row["period"] == "interim") == 1


def test_parked_source_hunter_tpt_l_ftse_smallcap_has_fetchable_ir():
    """eng-20260911-05: TPT.L has live toppsgroup.com FY2025/2024 AR + H1 statutory PDFs."""
    assert "TPT.L" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("TPT.L")
    assert len(rows) == 3
    urls = [row["url"] for row in rows]
    assert all("toppsgroup.com" in url for url in urls)
    assert any("topps-group-annual-report-2025.pdf" in url for url in urls)
    body = _live_fetch_filing_body(urls[0])
    assert body
    assert len(body) >= 50000


def test_fetch_filings_ir_allowlist_ftse_smallcap_aptd_l_builtins(tmp_path: Path):
    """Regression: APTD.L parked IWB — aptitudesoftware.com FY2025 ESEF + FY2024 AR + H1 statutory PDFs."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("APTD.L", path=allowlist_path)
    assert len(rows) == 3
    assert all(row["source"] == "ir_allowlist" for row in rows)
    urls = [row["url"] for row in rows]
    assert any("2138009VHA1WI2VKMA28-2025-12-31-T01.xhtml" in url for url in urls)
    assert any("Annual-Report.pdf" in url for url in urls)
    assert any("2024-H1-results-presentation-FINAL-PDF.pdf" in url for url in urls)
    assert sum(1 for row in rows if row["period"] == "interim") == 1


def test_parked_source_hunter_aptd_l_ftse_smallcap_has_fetchable_ir():
    """eng-20260911-07: APTD.L has live aptitudesoftware.com FY2025 ESEF + FY2024 AR + H1 PDFs.

    Live assert uses Annual-Report.pdf — the ESEF xhtml URL is currently Cloudflare 403.
    """
    assert "APTD.L" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("APTD.L")
    assert len(rows) == 3
    urls = [row["url"] for row in rows]
    assert all("aptitudesoftware.com" in url for url in urls)
    assert any("2138009VHA1WI2VKMA28-2025-12-31-T01.xhtml" in url for url in urls)
    annual = [row for row in rows if "Annual-Report.pdf" in row["url"]]
    assert len(annual) == 1
    body, source = _fetch_ir_allowlist_body(annual[0], ticker="APTD.L")
    assert body and source
    assert len(body) >= 50000


def test_fetch_filings_ir_allowlist_ftse_smallcap_dfs_l_builtins(tmp_path: Path):
    """Regression: DFS.L parked IWB — dfscorporate.co.uk FY25 prelims + FY2024 AR + H1 statutory PDFs."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("DFS.L", path=allowlist_path)
    assert len(rows) == 3
    assert all(row["source"] == "ir_allowlist" for row in rows)
    urls = [row["url"] for row in rows]
    assert any("fy25-preliminary-results.pdf" in url for url in urls)
    assert any("44642-dfs-ar-2024-web.pdf" in url for url in urls)
    assert any("dfs-interim-report-h1-fy25.pdf" in url for url in urls)


def test_parked_source_hunter_dfs_l_ftse_smallcap_has_fetchable_ir():
    """eng-20260911-08: DFS.L has live dfscorporate.co.uk FY25 prelims + FY2024 AR + H1 statutory PDFs."""
    assert "DFS.L" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("DFS.L")
    assert len(rows) == 3
    urls = [row["url"] for row in rows]
    assert all("dfscorporate.co.uk" in url for url in urls)
    assert any("fy25-preliminary-results.pdf" in url for url in urls)
    body = _live_fetch_filing_body(urls[0])
    assert body
    assert len(body) >= 50000


def test_fetch_filings_ir_allowlist_ftse_smallcap_foxt_l_builtins(tmp_path: Path):
    """Regression: FOXT.L parked IWB — foxtonsgroup.co.uk FY2025/2024 AR + H1 statutory PDFs."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("FOXT.L", path=allowlist_path)
    assert len(rows) == 3
    assert all(row["source"] == "ir_allowlist" for row in rows)
    urls = [row["url"] for row in rows]
    assert any("foxtons-annual-report-and-accounts-2025.pdf" in url for url in urls)
    assert any("foxtons-annual-report-and-accounts-2024.pdf" in url for url in urls)
    assert any("foxtons-group-plc-interim-results-2026.pdf" in url for url in urls)
    assert sum(1 for row in rows if row["period"] == "interim") == 1


def test_parked_source_hunter_foxt_l_ftse_smallcap_has_fetchable_ir():
    """eng-20260915-11: FOXT.L has live foxtonsgroup.co.uk FY2025/2024 AR + H1 statutory PDFs."""
    assert "FOXT.L" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("FOXT.L")
    assert len(rows) == 3
    urls = [row["url"] for row in rows]
    assert all("foxtonsgroup.co.uk" in url for url in urls)
    assert any("foxtons-annual-report-and-accounts-2025.pdf" in url for url in urls)
    _first_fetchable_allowlist_body(urls)


def test_fetch_filings_ir_allowlist_ftse_smallcap_gle_l_builtins(tmp_path: Path):
    """Regression: GLE.L parked IWB — mjgleesonplc.com FY2025/2024 AR + H1 statutory PDFs."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("GLE.L", path=allowlist_path)
    assert len(rows) == 3
    assert all(row["source"] == "ir_allowlist" for row in rows)
    urls = [row["url"] for row in rows]
    assert any("mj-gleeson-ar-2025.pdf" in url for url in urls)
    assert any("mjgleeson-ar-2024-web.pdf" in url for url in urls)
    assert any("results-for-the-half-year-ended-31-december-2024.pdf" in url for url in urls)
    assert sum(1 for row in rows if row["period"] == "interim") == 1


def test_parked_source_hunter_gle_l_ftse_smallcap_has_fetchable_ir():
    """eng-20260911-09: GLE.L has live mjgleesonplc.com FY2025/2024 AR + H1 statutory PDFs."""
    assert "GLE.L" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("GLE.L")
    assert len(rows) == 3
    urls = [row["url"] for row in rows]
    assert all("mjgleesonplc.com" in url for url in urls)
    assert any("mj-gleeson-ar-2025.pdf" in url for url in urls)
    body = _live_fetch_filing_body(urls[0])
    assert body
    assert len(body) >= 50000


def test_fetch_filings_ir_allowlist_ftse_smallcap_rec_l_builtins(tmp_path: Path):
    """Regression: REC.L parked IWB — recordfg.com FY2025/2024 AR + H1 FY25 statutory PDFs."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("REC.L", path=allowlist_path)
    assert len(rows) == 3
    assert all(row["source"] == "ir_allowlist" for row in rows)
    urls = [row["url"] for row in rows]
    assert any("2025-Annual-Report-Record-plc-1.pdf" in url for url in urls)
    assert any("2024-Annual-Report-Record-plc.pdf" in url for url in urls)
    assert any("2024-Half-Year-Report-Record-plc.pdf" in url for url in urls)
    assert sum(1 for row in rows if row["period"] == "interim") == 1


def test_parked_source_hunter_rec_l_ftse_smallcap_has_fetchable_ir():
    """eng-20260911-10: REC.L has live recordfg.com FY2025/2024 AR + H1 FY25 statutory PDFs."""
    assert "REC.L" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("REC.L")
    assert len(rows) == 3
    urls = [row["url"] for row in rows]
    assert all("recordfg.com" in url for url in urls)
    assert any("2025-Annual-Report-Record-plc-1.pdf" in url for url in urls)
    body = _live_fetch_filing_body(urls[0])
    assert body
    assert len(body) >= 50000


def test_fetch_filings_ir_allowlist_ftse_smallcap_clig_l_builtins(tmp_path: Path):
    """Regression: CLIG.L parked IWB — clig.com FY2026/2025 AR + H1 Dec-25 statutory PDFs."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("CLIG.L", path=allowlist_path)
    assert len(rows) == 3
    assert all(row["source"] == "ir_allowlist" for row in rows)
    urls = [row["url"] for row in rows]
    assert any(
        "Annual-Report-June-2026-City-of-London-Investment-Group-PLC.pdf" in url for url in urls
    )
    assert any(
        "Annual-Report-June-2025-City-of-London-Investment-Group-PLC.pdf" in url for url in urls
    )
    assert any("City-of-London-Investment-Group-PLC-Interim-Dec-25.pdf" in url for url in urls)
    assert sum(1 for row in rows if row["period"] == "interim") == 1


def test_parked_source_hunter_clig_l_ftse_smallcap_has_fetchable_ir():
    """eng-20261021-01: CLIG.L has live clig.com FY2026/2025 AR + H1 Dec-25 statutory PDFs."""
    assert "CLIG.L" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("CLIG.L")
    assert len(rows) == 3
    urls = [row["url"] for row in rows]
    assert all("clig.com" in url for url in urls)
    assert any(
        "Annual-Report-June-2026-City-of-London-Investment-Group-PLC.pdf" in url for url in urls
    )
    _first_fetchable_allowlist_body(urls)


def test_fetch_filings_ir_allowlist_aim_mpe_l_builtins(tmp_path: Path):
    """Regression: MPE.L buy-tier no_key_bodies — mpevans.co.uk FY2025/2024 AR + H1 statutory PDFs."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("MPE.L", path=allowlist_path)
    assert len(rows) == 3
    assert all(row["source"] == "ir_allowlist" for row in rows)
    urls = [row["url"] for row in rows]
    assert any("25_03_25-annual-report.pdf" in url for url in urls)
    assert any("2025-03-25-annual-report-2024.pdf" in url for url in urls)
    assert any("2025-09-15-Interim-report.pdf" in url for url in urls)
    assert sum(1 for row in rows if row["period"] == "interim") == 1


def test_parked_source_hunter_mpe_l_aim_has_fetchable_ir():
    """eng-20261013-03: MPE.L has live mpevans.co.uk FY2025/2024 AR + H1 statutory PDFs."""
    assert "MPE.L" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("MPE.L")
    assert len(rows) == 3
    urls = [row["url"] for row in rows]
    assert all("cloudfront.net/app/uploads" in url for url in urls)
    assert any("25_03_25-annual-report.pdf" in url for url in urls)
    _first_fetchable_allowlist_body(urls)


def test_fetch_filings_ir_allowlist_aim_dotd_l_builtins(tmp_path: Path):
    """Regression: DOTD.L buy-tier no_key_bodies — cdn.dotdigitalgroup.com FY2025/2024 AR + H1 statutory PDF."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("DOTD.L", path=allowlist_path)
    assert len(rows) == 3
    assert all(row["source"] == "ir_allowlist" for row in rows)
    urls = [row["url"] for row in rows]
    assert any("Annual-report-2025.pdf" in url for url in urls)
    assert any("Annual-Report-2024.pdf" in url for url in urls)
    assert any("Interim-Results-Dec-2025.pdf" in url for url in urls)
    assert sum(1 for row in rows if row["period"] == "interim") == 1
    assert sum(1 for row in rows if row["period"] == "annual") == 2


def test_parked_source_hunter_dotd_l_aim_has_fetchable_ir():
    """eng-20261013-06: DOTD.L has live cdn.dotdigitalgroup.com FY2025/2024 AR + H1 statutory PDFs."""
    assert "DOTD.L" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("DOTD.L")
    assert len(rows) == 3
    urls = [row["url"] for row in rows]
    assert all("cdn.dotdigitalgroup.com/group/" in url for url in urls)
    assert any("Annual-report-2025.pdf" in url for url in urls)
    _first_fetchable_allowlist_body(urls)


def test_fetch_filings_ir_allowlist_aim_caml_l_builtins(tmp_path: Path):
    """Regression: CAML.L buy-tier no_key_bodies — centralasiametals.com S3 FY2025/2024 AR + H1 statutory PDFs."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("CAML.L", path=allowlist_path)
    assert len(rows) == 3
    assert all(row["source"] == "ir_allowlist" for row in rows)
    urls = [row["url"] for row in rows]
    assert any("CAML_AR25_WEB.pdf" in url for url in urls)
    assert any("CAML-2024-Annual-Report.pdf" in url for url in urls)
    assert any("CAML_H1_2026_results_paged-1.pdf" in url for url in urls)
    assert sum(1 for row in rows if row["period"] == "interim") == 1
    assert sum(1 for row in rows if row["period"] == "annual") == 2


def test_parked_source_hunter_caml_l_aim_has_fetchable_ir():
    """eng-20261013-07: CAML.L has live centralasiametals.com S3 FY2025/2024 AR + H1 statutory PDFs."""
    assert "CAML.L" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("CAML.L")
    assert len(rows) == 3
    urls = [row["url"] for row in rows]
    assert all("wp-caml-2023.s3.eu-west-2.amazonaws.com" in url for url in urls)
    assert any("CAML_AR25_WEB.pdf" in url for url in urls)
    _first_fetchable_allowlist_body(urls)


def test_fetch_filings_ir_allowlist_aim_pebb_l_builtins(tmp_path: Path):
    """Regression: PEBB.L buy-tier no_key_bodies — thepebblegroup.com FY2025/2024 AR + HY26 statutory PDFs."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("PEBB.L", path=allowlist_path)
    assert len(rows) == 3
    assert all(row["source"] == "ir_allowlist" for row in rows)
    urls = [row["url"] for row in rows]
    assert any("272947_Pebble_Group_AR_Interactive.pdf" in url for url in urls)
    assert any("270065_Pebble_ARA_2024_INTERACTIVE3_FINAL.pdf" in url for url in urls)
    assert any("HY_26_Results_Statement" in url for url in urls)
    assert sum(1 for row in rows if row["period"] == "interim") == 1
    assert sum(1 for row in rows if row["period"] == "annual") == 2


def test_parked_source_hunter_pebb_l_aim_has_fetchable_ir():
    """eng-20261013-08: PEBB.L has live thepebblegroup.com FY2025/2024 AR + HY26 statutory PDFs."""
    assert "PEBB.L" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("PEBB.L")
    assert len(rows) == 3
    urls = [row["url"] for row in rows]
    assert all("thepebblegroup.com/application/files" in url for url in urls)
    assert any("272947_Pebble_Group_AR_Interactive.pdf" in url for url in urls)
    _first_fetchable_allowlist_body(urls)


def test_fetch_filings_ir_allowlist_aim_yngn_l_builtins(tmp_path: Path):
    """Regression: YNGN.L buy-tier no_key_bodies — youngs.co.uk FY2025/2024 AR + HY26 statutory PDFs."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("YNGN.L", path=allowlist_path)
    assert len(rows) == 3
    assert all(row["source"] == "ir_allowlist" for row in rows)
    urls = [row["url"] for row in rows]
    assert any("2025-Annual-Reports-and-Accounts.pdf" in url for url in urls)
    assert any("2024-annual-report-website-01-04-2024.pdf" in url for url in urls)
    assert any("HY26-Interim-Accounts.pdf" in url for url in urls)
    assert sum(1 for row in rows if row["period"] == "interim") == 1
    assert sum(1 for row in rows if row["period"] == "annual") == 2


def test_parked_source_hunter_yngn_l_aim_has_fetchable_ir():
    """eng-20261013-04: YNGN.L has live youngs.co.uk FY2025/2024 AR + HY26 statutory PDFs."""
    assert "YNGN.L" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("YNGN.L")
    assert len(rows) == 3
    urls = [row["url"] for row in rows]
    assert all("youngs.co.uk/wp-content/uploads" in url for url in urls)
    assert any("2025-Annual-Reports-and-Accounts.pdf" in url for url in urls)
    _first_fetchable_allowlist_body(urls)


def test_fetch_filings_ir_allowlist_aim_polr_l_builtins(tmp_path: Path):
    """Regression: POLR.L buy-tier no_key_bodies — polarcapital.co.uk FY2025/2024 audited + H1 statutory PDFs."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("POLR.L", path=allowlist_path)
    assert len(rows) == 3
    assert all(row["source"] == "ir_allowlist" for row in rows)
    urls = [row["url"] for row in rows]
    assert any("25_RNS_30.03.2025_Final" in url for url in urls)
    assert any("PCH_Final_Results_31-March-2024.pdf" in url for url in urls)
    assert any("25_RNS_30.09.2024_Final" in url for url in urls)
    assert sum(1 for row in rows if row["period"] == "interim") == 1
    assert sum(1 for row in rows if row["period"] == "annual") == 2
    assert "POLR.L" not in PARKED_SOURCE_HUNTER_SKIP


def test_parked_source_hunter_polr_l_aim_has_fetchable_ir():
    """eng-20261127-03: POLR.L has live polarcapital.co.uk FY2025/2024 audited + H1 statutory PDFs."""
    assert "POLR.L" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("POLR.L")
    assert len(rows) == 3
    urls = [row["url"] for row in rows]
    assert all("polarcapital.co.uk/static/documents" in url for url in urls)
    assert any("25_RNS_30.03.2025_Final" in url for url in urls)
    body = _live_fetch_filing_body(urls[0])
    assert len(body) >= 5000
    assert "polar capital" in body.lower()
    valid, reason = _validate_ir_allowlist_body_content(rows[0], body, ticker="POLR.L")
    assert valid, reason
    _first_fetchable_allowlist_body(urls)


def test_fetch_filings_ir_allowlist_tsx60_cnq_to_builtins(tmp_path: Path):
    """Regression: CNQ.TO parked IWB — cnrl.com AIF PDF that live-fetches."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("CNQ.TO", path=allowlist_path)
    assert len(rows) == 1
    assert all(row["source"] == "ir_allowlist" for row in rows)
    urls = [row["url"] for row in rows]
    assert any("CNQ_2025-AIF-March-25-2026.pdf" in url for url in urls)
    assert sum(1 for row in rows if row["period"] == "annual") >= 1
    assert len(fetch_filings_ir_allowlist("CNQ", path=allowlist_path)) == 1


def test_parked_source_hunter_cnq_to_tsx60_has_fetchable_ir():
    """eng-20260911-11: CNQ.TO has a live-fetchable cnrl.com AIF PDF."""
    assert "CNQ.TO" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("CNQ.TO")
    assert len(rows) == 1
    urls = [row["url"] for row in rows]
    assert any("cnrl.com" in url and url.endswith(".pdf") for url in urls)
    body = _live_fetch_filing_body(urls[0])
    assert body
    assert len(body) >= 50000


def test_fetch_filings_ir_allowlist_tsx60_ntr_to_builtins(tmp_path: Path):
    """Regression: NTR.TO parked IWB — SEC FY2025 40-F + financial-statements exhibit PDF."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("NTR.TO", path=allowlist_path)
    assert len(rows) == 2
    assert all(row["source"] == "ir_allowlist" for row in rows)
    urls = [row["url"] for row in rows]
    assert any("d56746d40f.htm" in url for url in urls)
    assert any("d56746dex9931.pdf" in url for url in urls)
    assert sum(1 for row in rows if row["period"] == "annual") >= 1
    assert len(fetch_filings_ir_allowlist("NTR", path=allowlist_path)) == 2


def _live_fetch_filing_body(url: str, *, attempts: int = 3, min_len: int = 1) -> str:
    """Retry live SEC/IR body fetch; transport-only skip; fail on dead URLs."""
    return hunter_live_filing_body(url, attempts=attempts, min_len=min_len)


def test_parked_source_hunter_ntr_to_tsx60_has_fetchable_ir():
    """eng-20260911-12: NTR.TO has live-fetchable SEC 40-F statutory filings."""
    assert "NTR.TO" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("NTR.TO")
    assert len(rows) == 2
    urls = [row["url"] for row in rows]
    assert all("sec.gov" in url for url in urls)
    pdf_url = next(url for url in urls if url.endswith(".pdf"))
    body = _live_fetch_filing_body(pdf_url)
    assert len(body) >= 50000


def test_fetch_filings_ir_allowlist_tsx60_su_to_builtins(tmp_path: Path):
    """Regression: SU.TO IWB — SEC 40-F / Q2 6-K financial exhibit HTML (suncor.com is 403)."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("SU.TO", path=allowlist_path)
    assert len(rows) == 5
    assert all(row["source"] == "ir_allowlist" for row in rows)
    urls = [row["url"] for row in rows]
    assert any("su-20251231xex99d1.htm" in url for url in urls)
    assert any("su-20250630xex99d1.htm" in url for url in urls)
    assert {row["period"] for row in rows} <= {"annual", "interim", "other"}
    assert len(fetch_filings_ir_allowlist("SU", path=allowlist_path)) == 5


def test_parked_source_hunter_su_to_tsx60_has_fetchable_ir():
    """eng-20260912-21: SU.TO has live-fetchable SEC statutory exhibit HTML."""
    assert "SU.TO" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("SU.TO")
    assert len(rows) == 5
    urls = [row["url"] for row in rows]
    assert all("sec.gov" in url for url in urls)
    mda_url = next(url for url in urls if "su-20250630xex99d1.htm" in url)
    body = _live_fetch_filing_body(mda_url)
    assert len(body) >= 50000


def test_fetch_filings_ir_allowlist_tsx60_sap_to_builtins(tmp_path: Path):
    """Regression: SAP.TO leftover — saputo.com Canto annual report + FY26 Q4 MD&A PDFs."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("SAP.TO", path=allowlist_path)
    assert len(rows) == 2
    assert all(row["source"] == "ir_allowlist" for row in rows)
    urls = [row["url"] for row in rows]
    assert any("SAP_Annual+Report+2026" in url for url in urls)
    assert any("Q4_2026_MD" in url for url in urls)
    assert sum(1 for row in rows if row["period"] == "annual") >= 1
    assert sum(1 for row in rows if row["period"] == "interim") >= 1
    # Bare "SAP" is SAP SE (US ADR, and the base symbol of SAP.DE): no Saputo documents.
    assert fetch_filings_ir_allowlist("SAP", path=allowlist_path) == []
    assert not any(
        "saputo" in row["url"] for row in fetch_filings_ir_allowlist("SAP.DE", path=allowlist_path)
    )


def test_parked_source_hunter_sap_to_tsx60_has_fetchable_ir():
    """eng-20261103-03: SAP.TO has live-fetchable saputo.canto.com statutory PDFs."""
    assert "SAP.TO" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("SAP.TO")
    assert len(rows) == 2
    urls = [row["url"] for row in rows]
    assert all("saputo.canto.com" in url for url in urls)
    annual_url = next(url for url in urls if "Annual+Report+2026" in url)
    body = _live_fetch_filing_body(annual_url)
    assert len(body) >= 50000


def test_fetch_filings_ir_allowlist_tsx60_teck_b_to_builtins(tmp_path: Path):
    """Regression: TECK-B.TO leftover — SEC FY2025 AIF/MD&A + Q2 2026 interim EX-99.1 HTML."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("TECK-B.TO", path=allowlist_path)
    assert len(rows) == 3
    assert all(row["source"] == "ir_allowlist" for row in rows)
    urls = [row["url"] for row in rows]
    assert any("xexx991aif.htm" in url for url in urls)
    assert any("xexx993mda.htm" in url for url in urls)
    assert any("eh260819956_ex9901.htm" in url for url in urls)
    assert sum(1 for row in rows if row["period"] == "annual") >= 2
    assert sum(1 for row in rows if row["period"] == "interim") >= 1
    assert len(fetch_filings_ir_allowlist("TECK-B", path=allowlist_path)) == 3


def test_parked_source_hunter_teck_b_to_tsx60_has_fetchable_ir():
    """eng-20261103-04: TECK-B.TO has live-fetchable SEC 40-F / 6-K statutory HTML."""
    assert "TECK-B.TO" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("TECK-B.TO")
    assert len(rows) == 3
    urls = [row["url"] for row in rows]
    assert all("sec.gov" in url for url in urls)
    aif_url = next(url for url in urls if "xexx991aif.htm" in url)
    body = _live_fetch_filing_body(aif_url)
    assert len(body) >= 50000


def test_fetch_filings_ir_allowlist_tsx60_mg_to_builtins(tmp_path: Path):
    """Regression: MG.TO leftover — SEC FY2025 AIF/MD&A + Q2 2026 interim EX-99.2 HTML."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("MG.TO", path=allowlist_path)
    assert len(rows) == 3
    assert all(row["source"] == "ir_allowlist" for row in rows)
    urls = [row["url"] for row in rows]
    assert any("d20215dex991.htm" in url for url in urls)
    assert any("d20215dex992.htm" in url for url in urls)
    assert any("tm2618646d1_ex99-2.htm" in url for url in urls)
    assert sum(1 for row in rows if row["period"] == "annual") >= 2
    assert sum(1 for row in rows if row["period"] == "interim") >= 1
    assert len(fetch_filings_ir_allowlist("MGA", path=allowlist_path)) == 3


def test_parked_source_hunter_mg_to_tsx60_has_fetchable_ir():
    """eng-20261103-06: MG.TO has live-fetchable Magna International SEC statutory HTML."""
    assert "MG.TO" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("MG.TO")
    assert len(rows) == 3
    urls = [row["url"] for row in rows]
    assert all("sec.gov" in url for url in urls)
    aif_url = next(url for url in urls if "d20215dex991.htm" in url)
    body = _live_fetch_filing_body(aif_url)
    assert len(body) >= 50000


def test_fetch_filings_ir_allowlist_tsx60_abx_to_builtins(tmp_path: Path):
    """Regression: ABX.TO leftover — SEC FY2025 AIF + Q2 2026 interim 6-K EX-99.1/99.2 HTML."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("ABX.TO", path=allowlist_path)
    assert len(rows) == 3
    assert all(row["source"] == "ir_allowlist" for row in rows)
    urls = [row["url"] for row in rows]
    assert any("d833573dex991.htm" in url for url in urls)
    assert any("d67611dex991.htm" in url for url in urls)
    assert any("d67611dex992.htm" in url for url in urls)
    assert sum(1 for row in rows if row["period"] == "annual") >= 1
    assert sum(1 for row in rows if row["period"] == "interim") >= 2
    assert len(fetch_filings_ir_allowlist("ABX", path=allowlist_path)) == 3
    assert len(fetch_filings_ir_allowlist("GOLD", path=allowlist_path)) == 3


def test_parked_source_hunter_abx_to_tsx60_has_fetchable_ir():
    """eng-20261103-02: ABX.TO has live-fetchable Barrick Gold SEC statutory HTML."""
    assert "ABX.TO" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("ABX.TO")
    assert len(rows) == 3
    urls = [row["url"] for row in rows]
    assert all("sec.gov" in url for url in urls)
    aif_url = next(url for url in urls if "d833573dex991.htm" in url)
    body = _live_fetch_filing_body(aif_url)
    assert len(body) >= 50000


def test_fetch_filings_ir_allowlist_tsx60_cve_to_builtins(tmp_path: Path):
    """Regression: CVE.TO parked IWB — SEC FY2025 AIF/MD&A + Q3 2026 interim MD&A HTML."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("CVE.TO", path=allowlist_path)
    assert len(rows) == 3
    assert all(row["source"] == "ir_allowlist" for row in rows)
    urls = [row["url"] for row in rows]
    assert any("a2025annualinformationform.htm" in url for url in urls)
    assert any("a2025managementsdiscussion.htm" in url for url in urls)
    assert any("q32026managementsdiscussio.htm" in url for url in urls)
    assert sum(1 for row in rows if row["period"] == "annual") >= 1
    assert sum(1 for row in rows if row["period"] == "interim") >= 1
    assert {row["period"] for row in rows} <= {"annual", "interim", "other"}
    assert len(fetch_filings_ir_allowlist("CVE", path=allowlist_path)) == 3


def test_parked_source_hunter_cve_to_tsx60_has_fetchable_ir():
    """eng-20261104-03: CVE.TO has live-fetchable Cenovus Energy SEC statutory HTML."""
    assert "CVE.TO" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("CVE.TO")
    assert len(rows) == 3
    urls = [row["url"] for row in rows]
    assert all("sec.gov" in url for url in urls)
    aif_url = next(url for url in urls if "a2025annualinformationform.htm" in url)
    body = _live_fetch_filing_body(aif_url)
    assert len(body) >= 50000


def test_cve_to_sec_bodies_pass_ir_title_gate_via_issuer_alias():
    """Run-together SEC slugs carry no issuer token; the Cenovus alias must match the body."""
    from value_investor.research.filings import (
        _ESEF_ENTITY_SEARCH_ALIASES,
        _ir_body_title_tokens_match,
    )

    assert "Cenovus" in _ESEF_ENTITY_SEARCH_ALIASES["CVE"]
    row = {
        "id": "x",
        "url": "https://www.sec.gov/Archives/edgar/data/1475260/000147526026000008/"
        "a2025annualinformationform.htm",
    }
    body = "ANNUAL INFORMATION FORM Cenovus Energy Inc. For the year ended December 31, 2025"
    assert _ir_body_title_tokens_match(row, body, ticker="CVE.TO")
    assert not _ir_body_title_tokens_match(row, "Unrelated issuer annual form", ticker="CVE.TO")


def test_fetch_filings_ir_allowlist_tsx60_mfc_to_builtins(tmp_path: Path):
    """Regression: MFC.TO parked IWB — SEC FY2025 AIF/MD&A + Q3 2026 interim MD&A HTML."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("MFC.TO", path=allowlist_path)
    assert len(rows) == 3
    assert all(row["source"] == "ir_allowlist" for row in rows)
    urls = [row["url"] for row in rows]
    assert any("a2025annualmdareport.htm" in url for url in urls)
    assert any("aiffebruary2026.htm" in url for url in urls)
    assert any("a3q26form6-kxreporttoshare.htm" in url for url in urls)
    assert sum(1 for row in rows if row["period"] == "annual") >= 1
    assert sum(1 for row in rows if row["period"] == "interim") >= 1
    assert {row["period"] for row in rows} <= {"annual", "interim", "other"}
    assert len(fetch_filings_ir_allowlist("MFC", path=allowlist_path)) == 3


def test_parked_source_hunter_mfc_to_tsx60_has_fetchable_ir():
    """eng-20261107-01: MFC.TO has live-fetchable Manulife SEC statutory HTML."""
    assert "MFC.TO" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("MFC.TO")
    assert len(rows) == 3
    urls = [row["url"] for row in rows]
    assert all("sec.gov" in url for url in urls)
    mda_url = next(url for url in urls if "a2025annualmdareport.htm" in url)
    body = _live_fetch_filing_body(mda_url)
    assert len(body) >= 50000


def test_fetch_filings_ir_allowlist_tsx60_ppl_to_builtins(tmp_path: Path):
    """Regression: PPL.TO no_key_bodies — Pembina SEC FY2025 AIF + Q3 interim report HTML."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("PPL.TO", path=allowlist_path)
    assert len(rows) == 2
    assert all(row["source"] == "ir_allowlist" for row in rows)
    urls = [row["url"] for row in rows]
    assert any("aifppcq42025.htm" in url for url in urls)
    assert any("q32026interimreport.htm" in url for url in urls)
    assert sum(1 for row in rows if row["period"] == "annual") >= 1
    assert sum(1 for row in rows if row["period"] == "interim") >= 1
    assert {row["period"] for row in rows} <= {"annual", "interim", "other"}
    assert fetch_filings_ir_allowlist("PPL", path=allowlist_path) == []


def test_ppl_to_sec_bodies_pass_ir_title_gate_via_issuer_alias():
    """Pembina SEC slugs carry no issuer token; the PPL.TO alias must match the body."""
    from value_investor.research.filings import (
        _ESEF_ENTITY_SEARCH_ALIASES,
        _ir_body_title_tokens_match,
    )

    assert "Pembina" in _ESEF_ENTITY_SEARCH_ALIASES["PPL.TO"]
    row = {
        "id": "x",
        "url": "https://www.sec.gov/Archives/edgar/data/1546066/000154606626000014/aifppcq42025.htm",
    }
    body = "ANNUAL INFORMATION FORM Pembina Pipeline Corporation year ended December 31, 2025"
    assert _ir_body_title_tokens_match(row, body, ticker="PPL.TO")
    assert not _ir_body_title_tokens_match(row, "Unrelated issuer annual form", ticker="PPL.TO")


def test_parked_source_hunter_ppl_to_tsx60_has_fetchable_ir():
    """eng-20261108-02: PPL.TO has live-fetchable Pembina SEC statutory HTML."""
    assert "PPL.TO" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("PPL.TO")
    assert len(rows) == 2
    urls = [row["url"] for row in rows]
    assert all("sec.gov" in url for url in urls)
    aif_url = next(url for url in urls if "aifppcq42025.htm" in url)
    body = _live_fetch_filing_body(aif_url)
    assert len(body) >= 50000


def test_fetch_filings_ir_allowlist_tsx60_aem_to_builtins(tmp_path: Path):
    """Regression: AEM.TO parked IWB — SEC FY2025 annual MD&A + Q2 2026 interim MD&A HTML."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("AEM.TO", path=allowlist_path)
    assert len(rows) == 2
    assert all(row["source"] == "ir_allowlist" for row in rows)
    urls = [row["url"] for row in rows]
    assert any("aem-20251231xex99d3.htm" in url for url in urls)
    assert any("tm2619289d3_ex99-1.htm" in url for url in urls)
    assert sum(1 for row in rows if row["period"] == "annual") >= 1
    assert sum(1 for row in rows if row["period"] == "interim") >= 1
    assert {row["period"] for row in rows} <= {"annual", "interim", "other"}
    assert len(fetch_filings_ir_allowlist("AEM", path=allowlist_path)) == 2


def test_parked_source_hunter_aem_to_tsx60_has_fetchable_ir():
    """eng-20261112-04: AEM.TO has live-fetchable Agnico Eagle SEC statutory HTML."""
    assert "AEM.TO" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("AEM.TO")
    assert len(rows) == 2
    urls = [row["url"] for row in rows]
    assert all("sec.gov" in url for url in urls)
    annual_url = next(url for url in urls if "aem-20251231xex99d3.htm" in url)
    body = _live_fetch_filing_body(annual_url)
    assert len(body) >= 50000


def test_fetch_filings_ir_allowlist_tsx60_ctc_a_to_builtins(tmp_path: Path):
    """Regression: CTC-A.TO parked IWB — q4cdn FY2025 annual report + AIF PDFs."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("CTC-A.TO", path=allowlist_path)
    assert len(rows) == 2
    assert all(row["source"] == "ir_allowlist" for row in rows)
    urls = [row["url"] for row in rows]
    assert any("2025-Annual-Report-to-Shareholders" in url for url in urls)
    assert any("AIF-EN.pdf" in url for url in urls)
    assert sum(1 for row in rows if row["period"] == "annual") >= 2
    assert len(fetch_filings_ir_allowlist("CTC-A", path=allowlist_path)) == 2


def test_parked_source_hunter_ctc_a_to_tsx60_has_fetchable_ir():
    """eng-20261115-08: CTC-A.TO has live-fetchable corp.canadiantire.ca q4cdn statutory PDFs."""
    assert "CTC-A.TO" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("CTC-A.TO")
    assert len(rows) == 2
    urls = [row["url"] for row in rows]
    assert all("q4cdn.com" in url and url.endswith(".pdf") for url in urls)
    annual_url = next(url for url in urls if "Annual-Report" in url)
    body = _live_fetch_filing_body(annual_url)
    assert len(body) >= 50000


def test_fetch_filings_ir_allowlist_tsx60_k_to_builtins(tmp_path: Path):
    """Regression: K.TO parked IWB — SEC FY2025 MD&A + Q2 2026 interim 6-K EX-99.1 HTML."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("K.TO", path=allowlist_path)
    assert len(rows) == 2
    assert all(row["source"] == "ir_allowlist" for row in rows)
    urls = [row["url"] for row in rows]
    assert any("kgc-20251231xex99d2.htm" in url for url in urls)
    assert any("tm2621038d1_ex99-1.htm" in url for url in urls)
    assert sum(1 for row in rows if row["period"] == "annual") == 1
    assert sum(1 for row in rows if row["period"] == "interim") == 1
    assert len(fetch_filings_ir_allowlist("K", path=allowlist_path)) == 2
    assert len(fetch_filings_ir_allowlist("KGC", path=allowlist_path)) == 2


def test_parked_source_hunter_k_to_tsx60_has_fetchable_ir():
    """eng-20261119-02: K.TO has live-fetchable Kinross Gold SEC statutory HTML."""
    assert "K.TO" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("K.TO")
    assert len(rows) == 2
    urls = [row["url"] for row in rows]
    assert all("sec.gov" in url for url in urls)
    annual_url = next(url for url in urls if "kgc-20251231xex99d2.htm" in url)
    body = _live_fetch_filing_body(annual_url)
    assert len(body) >= 50000


def test_fetch_filings_ir_allowlist_tsx60_mru_to_builtins(tmp_path: Path):
    """Regression: MRU.TO parked IWB — corpo.metro.ca FY2025 annual + Q3 2026 interim PDFs."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("MRU.TO", path=allowlist_path)
    assert len(rows) == 2
    assert all(row["source"] == "ir_allowlist" for row in rows)
    urls = [row["url"] for row in rows]
    assert any("annual_report_2025_EN.pdf" in url for url in urls)
    assert any("2026-Third-Quarter-Results.pdf" in url for url in urls)
    assert sum(1 for row in rows if row["period"] == "annual") == 1
    assert sum(1 for row in rows if row["period"] == "interim") == 1
    assert len(fetch_filings_ir_allowlist("MRU", path=allowlist_path)) == 2


def test_parked_source_hunter_mru_to_tsx60_has_fetchable_ir():
    """eng-20261221-14: MRU.TO has live-fetchable corpo.metro.ca statutory PDFs."""
    assert "MRU.TO" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("MRU.TO")
    assert len(rows) == 2
    urls = [row["url"] for row in rows]
    assert all("corpo.metro.ca" in url and url.endswith(".pdf") for url in urls)
    annual_url = next(url for url in urls if "annual_report" in url)
    body = _live_fetch_filing_body(annual_url)
    assert len(body) >= 50000


def test_parked_source_hunter_skip_cp_to_tsx60():
    """eng-20261210-02: CP.TO leftover IWB is google_news_tsx PR noise, not missing 10-K/10-Q."""
    assert "CP.TO" in PARKED_SOURCE_HUNTER_SKIP
    reason = PARKED_SOURCE_HUNTER_SKIP["CP.TO"]
    assert "google_news_tsx" in reason
    assert "misattributed" in reason
    assert "10-K" in reason
    assert "sec_edgar" in reason
    assert fetch_filings_ir_allowlist("CP.TO") == []


def test_parked_source_hunter_skip_tri_to_tsx60():
    """eng-20260914-01: TRI.TO leftover IWB is SEC 6-K cover HTML, not missing 40-F/interim."""
    assert "TRI.TO" in PARKED_SOURCE_HUNTER_SKIP
    reason = PARKED_SOURCE_HUNTER_SKIP["TRI.TO"]
    assert "6-K" in reason
    assert "EX-99.1" in reason
    assert "40-F" in reason
    assert fetch_filings_ir_allowlist("TRI.TO") == []


def test_parked_source_hunter_ultp_l_ftse_smallcap_skip():
    """eng-20260911-06: ULTP.L Investegate RNS fails allowlist live-fetch title_mismatch; IR bot-gated."""
    assert "ULTP.L" in PARKED_SOURCE_HUNTER_SKIP
    reason = PARKED_SOURCE_HUNTER_SKIP["ULTP.L"]
    assert "title_mismatch" in reason
    assert "Investegate" in reason
    assert "bot-gated" in reason
    assert fetch_filings_ir_allowlist("ULTP.L") == []


def test_ir_allowlist_sec_edgar_body_accepts_issuer_alias_tokens():
    """SEC 20-F inline HTML may omit URL filename tokens; issuer aliases must suffice."""
    url = "https://www.sec.gov/Archives/edgar/data/1114448/000111444826000004/nvs-20251231.htm"
    row = {
        "id": "hunter_gate",
        "url": url,
        "period": "annual",
        "source": "ir_allowlist",
        "headline": "20-F",
    }
    body = _live_fetch_filing_body(url)
    valid, reason = _validate_ir_allowlist_body_content(row, body, ticker="NOVN.SW")
    assert valid, reason


def test_fetch_filings_ir_allowlist_euro_depth_novn_sw_builtins(tmp_path: Path):
    """Regression: NOVN.SW parked IWB — SEC FY2025 20-F + novartis.com statutory PDFs."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("NOVN.SW", path=allowlist_path)
    assert len(rows) == 3
    assert all(row["source"] == "ir_allowlist" for row in rows)
    urls = [row["url"] for row in rows]
    assert any(
        "sec.gov/Archives/edgar/data/1114448" in url and url.endswith("nvs-20251231.htm")
        for url in urls
    )
    assert any(
        "novartis.com" in url and "q4-2025-interim-financial-report-en.pdf" in url for url in urls
    )
    assert any(
        "novartis.com" in url and "2025-01-interim-financial-report-en.pdf" in url for url in urls
    )
    assert {row["period"] for row in rows} == {"annual", "interim"}


def test_parked_source_hunter_novn_sw_euro_depth_has_fetchable_ir():
    """eng-20260910-01: NOVN.SW has live SEC 20-F + novartis.com FY2025/H1 statutory PDFs."""
    assert "NOVN.SW" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("NOVN.SW")
    assert len(rows) == 3
    urls = [row["url"] for row in rows]
    assert any(url.endswith("nvs-20251231.htm") for url in urls)
    assert any("q4-2025-interim-financial-report-en.pdf" in url for url in urls)
    assert any("2025-01-interim-financial-report-en.pdf" in url for url in urls)


def test_fetch_filings_ir_allowlist_euro_depth_aze_br_builtins(tmp_path: Path):
    """Regression: AZE.BR parked IWB — azelis.com FY2025 integrated + H1 financial PDFs."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("AZE.BR", path=allowlist_path)
    assert len(rows) == 2
    assert all(row["source"] == "ir_allowlist" for row in rows)
    urls = [row["url"] for row in rows]
    assert any("Integrated%20report%202025" in url for url in urls)
    assert any("AZELIS~1_1.PDF" in url for url in urls)


def test_load_ir_url_allowlist_canonicalizes_aze_br_dead_investors_url(tmp_path: Path):
    """Dead /en/investors URL in research_ir_urls.json maps to live integrated report PDF."""
    dead = "https://www.azelis.com/en/investors"
    live = _BUILTIN_IR_URLS["AZE.BR"][0]
    path = tmp_path / "ir.json"
    path.write_text(json.dumps({"urls": {"AZE.BR": [dead]}}), encoding="utf-8")
    mapping = load_ir_url_allowlist(path)
    assert live in mapping["AZE.BR"]
    assert dead not in mapping["AZE.BR"]
    rows = fetch_filings_ir_allowlist("AZE.BR", path=path)
    assert any(row["url"] == live for row in rows)


def test_refetch_ir_allowlist_migrates_aze_br_dead_url(tmp_path: Path, monkeypatch):
    """Indexed unfetchable AZE.BR IR row is rewritten to the live integrated report URL."""
    dead = "https://www.azelis.com/en/investors"
    live = _BUILTIN_IR_URLS["AZE.BR"][0]
    allowlist_path = tmp_path / "ir_urls.json"
    allowlist_path.write_text(json.dumps({"urls": {"AZE.BR": [dead]}}), encoding="utf-8")
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    (filings_dir / "filings_index.json").write_text(
        json.dumps(
            {
                "filings": [
                    {
                        "id": "ir_74c675ac57e5ee2b",
                        "source": "ir_allowlist",
                        "headline": "IR allowlist document — investors",
                        "url": dead,
                        "period": "other",
                        "has_body": False,
                        "unfetchable": True,
                        "unfetchable_reason": "ir_allowlist_fetch_failed",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    def fake_fetch(_row, *, ticker, company_name="", investegate_cache=None):
        return "Azelis Group NV consolidated income statement revenue gross profit " * 20, "pdf"

    monkeypatch.setattr(
        "value_investor.research.filings._fetch_ir_allowlist_body",
        fake_fetch,
    )
    result = refetch_ir_allowlist_filing_bodies(
        filings_dir,
        "AZE.BR",
        max_bodies=5,
        allowlist_path=allowlist_path,
    )
    assert result["fetched"] == 1
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    row = saved["filings"][0]
    assert row["url"] == live
    assert row.get("unfetchable") is not True
    assert row["has_body"] is True


def test_parked_source_hunter_aze_br_euro_depth_has_fetchable_ir():
    """eng-20260909-07: AZE.BR has live azelis.com FY2025 integrated + H1 financial PDFs (re-hunt confirmed)."""
    assert "AZE.BR" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("AZE.BR")
    assert len(rows) == 2
    assert any("Integrated%20report%202025" in row["url"] for row in rows)
    assert any("AZELIS~1_1.PDF" in row["url"] for row in rows)


def test_fetch_filings_ir_allowlist_euro_depth_c5h_ir_builtins(tmp_path: Path):
    """Regression: C5H.IR parked IWB — annualreport2025.cairnhomes.com AR25 financial statements PDF."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("C5H.IR", path=allowlist_path)
    assert len(rows) == 1
    assert all(row["source"] == "ir_allowlist" for row in rows)
    assert rows[0]["period"] == "annual"
    assert "website-files.com" in rows[0]["url"]
    assert "AR25%20Financial%20statements" in rows[0]["url"]


def test_load_ir_url_allowlist_canonicalizes_c5h_ir_dead_investors_hub(tmp_path: Path):
    """Dead cairnhomes.com/investors hub maps to live AR25 financial statements CDN PDF."""
    dead = "https://www.cairnhomes.com/investors/"
    live = _BUILTIN_IR_URLS["C5H.IR"][0]
    path = tmp_path / "ir.json"
    path.write_text(json.dumps({"urls": {"C5H.IR": [dead]}}), encoding="utf-8")
    mapping = load_ir_url_allowlist(path)
    assert live in mapping["C5H.IR"]
    assert dead not in mapping["C5H.IR"]
    rows = fetch_filings_ir_allowlist("C5H.IR", path=path)
    assert any(row["url"] == live for row in rows)


def test_parked_source_hunter_c5h_ir_euro_depth_has_fetchable_ir():
    """eng-20260909-09: C5H.IR has live annualreport2025 CDN FY2025 financial statements PDF."""
    assert "C5H.IR" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("C5H.IR")
    assert len(rows) == 1
    assert rows[0]["period"] == "annual"
    assert "website-files.com" in rows[0]["url"]
    assert "AR25%20Financial%20statements" in rows[0]["url"]


def test_parked_source_hunter_dg_pa_euro_depth_has_fetchable_ir():
    """eng-20260909-10: DG.PA has live vinci.com FY2025 accounts + H1/Q1 statutory PDFs."""
    assert "DG.PA" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("DG.PA")
    assert len(rows) == 4
    assert any("2025-vinci-consolidated-financial-statements" in row["url"] for row in rows)
    assert any(
        "first-quarter-2026-stable-revenue-increase-in-order-intake" in row["url"] for row in rows
    )


def test_mc_pa_ir_allowlist_uses_globenewswire_pdf_not_html():
    rows = fetch_filings_ir_allowlist("MC.PA")
    urls = [row["url"] for row in rows]
    assert len(urls) == 1
    assert all("globenewswire.com/Resource/Download" in url for url in urls)
    assert all(url.endswith("press-release-lvmh-2025-annual-results.pdf") for url in urls)
    assert all("globenewswire.com/news-release" not in url for url in urls)


def test_fetch_filings_ir_allowlist_euro_depth_mc_pa_builtins(tmp_path: Path):
    """Regression: MC.PA parked IWB — ml-eu GlobeNewswire FY2025 results PDF."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("MC.PA", path=allowlist_path)
    assert len(rows) == 1
    assert rows[0]["source"] == "ir_allowlist"
    assert "d18b2bea-e144-44ea-9f53-71cd9cca8440" in rows[0]["url"]
    assert rows[0]["url"].endswith("press-release-lvmh-2025-annual-results.pdf")
    assert rows[0]["period"] == "annual"


def test_load_ir_url_allowlist_canonicalizes_mc_pa_dead_globenewswire_urls(tmp_path: Path):
    """Dead GlobeNewswire HTML maps to live ml-eu FY2025 results PDF."""
    dead_html = (
        "https://www.globenewswire.com/news-release/2026/01/27/3226833/0/en/"
        "LVMH-Solid-performance-in-a-disrupted-global-economic-and-geopolitical-environment.html"
    )
    bare_uuid = (
        "https://ml-eu.globenewswire.com/Resource/Download/d18b2bea-e144-44ea-9f53-71cd9cca8440"
    )
    live = _BUILTIN_IR_URLS["MC.PA"][0]
    path = tmp_path / "ir.json"
    path.write_text(json.dumps({"urls": {"MC.PA": [dead_html, bare_uuid]}}), encoding="utf-8")
    mapping = load_ir_url_allowlist(path)
    assert live in mapping["MC.PA"]
    assert dead_html not in mapping["MC.PA"]
    assert bare_uuid not in mapping["MC.PA"]


def test_refetch_ir_allowlist_migrates_mc_pa_dead_globenewswire_url(tmp_path: Path, monkeypatch):
    """Indexed unfetchable MC.PA GlobeNewswire HTML row is rewritten to ml-eu results PDF."""
    dead = (
        "https://www.globenewswire.com/news-release/2026/01/27/3226833/0/en/"
        "LVMH-Solid-performance-in-a-disrupted-global-economic-and-geopolitical-environment.html"
    )
    live = _BUILTIN_IR_URLS["MC.PA"][0]
    allowlist_path = tmp_path / "ir_urls.json"
    allowlist_path.write_text(json.dumps({"urls": {"MC.PA": [live]}}), encoding="utf-8")
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    (filings_dir / "filings_index.json").write_text(
        json.dumps(
            {
                "filings": [
                    {
                        "id": "ir_5de3c6a77a728881",
                        "source": "ir_allowlist",
                        "headline": "IR allowlist document — LVMH-Solid-performance.html",
                        "url": dead,
                        "period": "other",
                        "has_body": False,
                        "unfetchable": True,
                        "unfetchable_reason": "ir_allowlist_fetch_failed",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    def fake_fetch(_row, *, ticker, company_name="", investegate_cache=None):
        return (
            "LVMH Moët Hennessy Louis Vuitton revenue profit from recurring operations "
            "operating free cash flow consolidated " * 20,
            "pdf",
        )

    monkeypatch.setattr(
        "value_investor.research.filings._fetch_ir_allowlist_body",
        fake_fetch,
    )
    result = refetch_ir_allowlist_filing_bodies(
        filings_dir,
        "MC.PA",
        max_bodies=5,
        allowlist_path=allowlist_path,
    )
    assert result["fetched"] == 1
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    row = saved["filings"][0]
    assert row["url"] == live
    assert row.get("unfetchable") is not True
    assert row["has_body"] is True


def test_parked_source_hunter_mc_pa_euro_depth_has_fetchable_ir():
    """eng-20260930-02: MC.PA has live ml-eu GlobeNewswire FY2025 results PDF."""
    assert "MC.PA" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("MC.PA")
    assert len(rows) == 1
    assert "d18b2bea-e144-44ea-9f53-71cd9cca8440" in rows[0]["url"]
    assert rows[0]["url"].endswith("press-release-lvmh-2025-annual-results.pdf")


def test_fetch_filings_ir_allowlist_euro_depth_wkl_as_builtins(tmp_path: Path):
    """Regression: WKL.AS parked IWB — contenthub FY2025 annual + full-year + H1 2026 PDFs."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("WKL.AS", path=allowlist_path)
    assert len(rows) == 3
    assert all(row["source"] == "ir_allowlist" for row in rows)
    urls = [row["url"] for row in rows]
    assert any("wolters-kluwer-2025-annual-report-pdf" in url for url in urls)
    assert any("wolters-kluwer-2025-full-year-results" in url for url in urls)
    assert any("wolters-kluwer-2026-half-year-results" in url for url in urls)
    assert {row["period"] for row in rows} == {"annual", "interim"}


def test_load_ir_url_allowlist_canonicalizes_wkl_as_dead_globenewswire_urls(tmp_path: Path):
    """Dead GlobeNewswire HTML/PDF URLs map to live contenthub statutory PDFs."""
    dead_html = (
        "https://www.globenewswire.com/news-release/2026/02/25/3244280/0/en/"
        "Wolters-Kluwer-2025-Full-Year-Report.html"
    )
    dead_pdf = (
        "https://ml-eu.globenewswire.com/Resource/Download/38679066-656c-433a-8fcd-02c538a9b417"
    )
    live = _BUILTIN_IR_URLS["WKL.AS"][1]
    path = tmp_path / "ir.json"
    path.write_text(json.dumps({"urls": {"WKL.AS": [dead_html, dead_pdf]}}), encoding="utf-8")
    mapping = load_ir_url_allowlist(path)
    assert live in mapping["WKL.AS"]
    assert dead_html not in mapping["WKL.AS"]
    assert dead_pdf not in mapping["WKL.AS"]
    rows = fetch_filings_ir_allowlist("WKL.AS", path=path)
    assert any(row["url"] == live for row in rows)


def test_parked_source_hunter_wkl_as_euro_depth_has_fetchable_ir():
    """eng-20260911-01: WKL.AS has live contenthub FY2025 annual + full-year + H1 2026 PDFs."""
    assert "WKL.AS" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("WKL.AS")
    assert len(rows) == 3
    urls = [row["url"] for row in rows]
    assert all("contenthub.wolterskluwer.com" in url for url in urls)
    assert all("globenewswire.com" not in url for url in urls)
    assert any("wolters-kluwer-2025-annual-report-pdf" in url for url in urls)
    assert any("wolters-kluwer-2026-half-year-results" in url for url in urls)


def test_fetch_filings_ir_allowlist_euro_depth_dq7a_ir_builtins(tmp_path: Path):
    """Regression: DQ7A.IR awaiting_periodic_report — donegaligroup.com FY2025 AR + H1 PDFs."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("DQ7A.IR", path=allowlist_path)
    assert len(rows) == 2
    assert all(row["source"] == "ir_allowlist" for row in rows)
    urls = [row["url"] for row in rows]
    assert all(url.startswith("http://www.donegaligroup.com/") for url in urls)
    assert any("annual-report-financial-statements-310825" in url for url in urls)
    assert any("stock-exchange-release-280225" in url for url in urls)
    assert sum(1 for row in rows if row["period"] == "annual") == 1
    assert sum(1 for row in rows if row["period"] == "interim") == 1


def test_load_ir_url_allowlist_canonicalizes_dq7a_ir_misattributed_dcc_url(tmp_path: Path):
    """Dead DCC plc PDF misattributed to DQ7A.IR maps to Donegal FY2025 annual report."""
    dead = (
        "https://www.dcc.ie/~/media/Files/D/Dcc-Corp-v3/documents/investors/"
        "annual-and-sustainability-reports/2025/annual-report-2025.pdf"
    )
    live = _BUILTIN_IR_URLS["DQ7A.IR"][0]
    path = tmp_path / "ir.json"
    path.write_text(json.dumps({"urls": {"DQ7A.IR": [dead]}}), encoding="utf-8")
    mapping = load_ir_url_allowlist(path)
    assert live in mapping["DQ7A.IR"]
    assert dead not in mapping["DQ7A.IR"]
    rows = fetch_filings_ir_allowlist("DQ7A.IR", path=path)
    assert any(row["url"] == live for row in rows)


def test_parked_source_hunter_dq7a_ir_euro_depth_has_fetchable_ir():
    """eng-20260912-01: DQ7A.IR donegaligroup.com http PDFs fetch substantive FY2025 bodies."""
    assert "DQ7A.IR" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("DQ7A.IR")
    assert len(rows) == 2
    annual = next(row for row in rows if "annual-report-financial-statements-310825" in row["url"])
    assert annual["url"].startswith("http://")
    body = fetch_filing_body(annual["url"])
    assert body
    assert len(body) >= 10_000
    assert "Donegal Investment Group" in body
    valid, reason = _validate_ir_allowlist_body_content(annual, body, ticker="DQ7A.IR")
    assert valid, reason
    https_annual = annual["url"].replace("http://", "https://", 1)
    body_via_https = fetch_filing_body(https_annual)
    assert body_via_https
    interim = next(row for row in rows if "stock-exchange-release-280225" in row["url"])
    interim_body = fetch_filing_body(interim["url"])
    assert interim_body
    valid_i, reason_i = _validate_ir_allowlist_body_content(interim, interim_body, ticker="DQ7A.IR")
    assert valid_i, reason_i


def test_load_ir_url_allowlist_canonicalizes_dq7a_ir_https_donegal_to_http(tmp_path: Path):
    """eng-20260912-01: stale https donegaligroup.com IR URLs rewrite to fetchable http PDFs."""
    https_annual = (
        "https://www.donegaligroup.com/media/1316/"
        "donegal-investment-group-annual-report-financial-statements-310825-final.pdf"
    )
    live = _BUILTIN_IR_URLS["DQ7A.IR"][0]
    path = tmp_path / "ir.json"
    path.write_text(json.dumps({"urls": {"DQ7A.IR": [https_annual]}}), encoding="utf-8")
    mapping = load_ir_url_allowlist(path)
    assert live in mapping["DQ7A.IR"]
    assert https_annual not in mapping["DQ7A.IR"]


def test_refetch_ir_allowlist_migrates_dq7a_ir_https_donegal_url(tmp_path: Path, monkeypatch):
    """Indexed unfetchable DQ7A.IR https rows migrate to http and clear unfetchable flags."""
    https_annual = (
        "https://www.donegaligroup.com/media/1316/"
        "donegal-investment-group-annual-report-financial-statements-310825-final.pdf"
    )
    live = _BUILTIN_IR_URLS["DQ7A.IR"][0]
    allowlist_path = tmp_path / "ir_urls.json"
    allowlist_path.write_text(json.dumps({"urls": {"DQ7A.IR": [live]}}), encoding="utf-8")
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    (filings_dir / "filings_index.json").write_text(
        json.dumps(
            {
                "filings": [
                    {
                        "id": "ir_f08afed1273ca029",
                        "source": "ir_allowlist",
                        "headline": "IR allowlist document — donegal annual report",
                        "url": https_annual,
                        "period": "annual",
                        "has_body": False,
                        "unfetchable": True,
                        "unfetchable_reason": "ir_allowlist_fetch_failed",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    def fake_fetch(_row, *, ticker, company_name="", investegate_cache=None):
        return "Donegal Investment Group plc consolidated financial statements " * 30, "pdf"

    monkeypatch.setattr(
        "value_investor.research.filings._fetch_ir_allowlist_body",
        fake_fetch,
    )
    result = refetch_ir_allowlist_filing_bodies(
        filings_dir,
        "DQ7A.IR",
        max_bodies=5,
        allowlist_path=allowlist_path,
    )
    assert result["fetched"] == 1
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    row = saved["filings"][0]
    assert row["url"] == live
    assert row.get("unfetchable") is not True
    assert row["has_body"] is True


def test_refetch_ir_allowlist_retries_dq7a_ir_http_unfetchable_donegal(tmp_path: Path, monkeypatch):
    """eng-20261111-01: live http donegaligroup.com rows retry after prior ir_allowlist_fetch_failed."""
    allowlist_path = tmp_path / "ir_urls.json"
    allowlist_path.write_text(
        json.dumps({"urls": {"DQ7A.IR": list(_BUILTIN_IR_URLS["DQ7A.IR"])}}),
        encoding="utf-8",
    )
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    filings: list[dict] = []
    for url in _BUILTIN_IR_URLS["DQ7A.IR"]:
        digest = __import__("hashlib").sha256(url.encode("utf-8")).hexdigest()[:16]
        filings.append(
            {
                "id": f"ir_{digest}",
                "source": "ir_allowlist",
                "headline": f"IR allowlist document — {url.rsplit('/', 1)[-1]}",
                "url": url,
                "period": "annual",
                "has_body": False,
                "unfetchable": True,
                "unfetchable_reason": "ir_allowlist_fetch_failed",
            }
        )
    (filings_dir / "filings_index.json").write_text(
        json.dumps({"filings": filings}),
        encoding="utf-8",
    )

    def fake_fetch(row, *, ticker, company_name="", investegate_cache=None):
        slug = str(row.get("url") or "").rsplit("/", 1)[-1]
        return f"Donegal Investment Group plc {slug} consolidated financial statements " * 20, "pdf"

    monkeypatch.setattr(
        "value_investor.research.filings._fetch_ir_allowlist_body",
        fake_fetch,
    )
    result = refetch_ir_allowlist_filing_bodies(
        filings_dir,
        "DQ7A.IR",
        max_bodies=5,
        allowlist_path=allowlist_path,
    )
    assert result["attempted"] == 2
    assert result["fetched"] >= 1
    assert result["skipped_unfetchable"] == 0
    assert int(result.get("retry_cleared") or 0) == 2
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    assert all(row.get("has_body") for row in saved["filings"])
    assert all(row.get("unfetchable") is not True for row in saved["filings"])


@patch("value_investor.research.filings.fetch_filing_body")
def test_refetch_euro_filings_primary_bodies_dq7a_ir_zero_body_gap(mock_fetch, tmp_path: Path):
    """eng-20261114-01: euro primary ingest retries stuck unfetchable Donegal IR (igc-20260912-01)."""
    from value_investor.research.filings import (
        _BUILTIN_IR_URLS,
        refetch_euro_filings_primary_bodies,
    )

    mock_fetch.return_value = (
        "Donegal Investment Group plc consolidated revenue operating profit cash flow " * 30
    )
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    filings: list[dict] = []
    for url in _BUILTIN_IR_URLS["DQ7A.IR"]:
        digest = __import__("hashlib").sha256(url.encode("utf-8")).hexdigest()[:16]
        filings.append(
            {
                "id": f"ir_{digest}",
                "source": "ir_allowlist",
                "headline": f"IR allowlist document — {url.rsplit('/', 1)[-1]}",
                "url": url,
                "period": "annual",
                "has_body": False,
                "unfetchable": True,
                "unfetchable_reason": "ir_allowlist_fetch_failed",
            }
        )
    (filings_dir / "filings_index.json").write_text(
        json.dumps({"filings": filings, "summary": {"with_body": 0, "total": len(filings)}}),
        encoding="utf-8",
    )
    result = refetch_euro_filings_primary_bodies(
        filings_dir,
        ticker="DQ7A.IR",
        company_name="Donegal Investment Group plc",
        max_bodies=5,
    )
    ir = result.get("ir_allowlist") or {}
    assert result["with_body_after"] >= 1
    assert result["fetched"] >= 1
    assert int(ir.get("skipped_unfetchable") or 0) == 0
    if int(ir.get("with_body_before") or 0) == 0:
        assert int(ir.get("retry_cleared") or 0) == 2
    payload = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    assert int(payload["summary"]["with_body"]) >= 1
    assert all(row.get("has_body") for row in payload.get("filings") or [])


def test_refetch_ir_allowlist_retries_dq7a_ir_legacy_unfetchable_reason(
    tmp_path: Path, monkeypatch
):
    """eng-20261115-01: Donegal IR rows with legacy unfetchable reasons retry (not skipped_unfetchable)."""
    from value_investor.research.filings import _BUILTIN_IR_URLS, refetch_ir_allowlist_filing_bodies

    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    filings: list[dict] = []
    for url in _BUILTIN_IR_URLS["DQ7A.IR"]:
        digest = __import__("hashlib").sha256(url.encode("utf-8")).hexdigest()[:16]
        filings.append(
            {
                "id": f"ir_{digest}",
                "source": "ir_allowlist",
                "headline": f"IR allowlist document — {url.rsplit('/', 1)[-1]}",
                "url": url,
                "period": "annual",
                "has_body": False,
                "unfetchable": True,
                "unfetchable_reason": "title_mismatch",
            }
        )
    (filings_dir / "filings_index.json").write_text(
        json.dumps({"filings": filings, "summary": {"with_body": 0, "total": len(filings)}}),
        encoding="utf-8",
    )

    def fake_fetch(_row, *, ticker, company_name="", investegate_cache=None):
        return "Donegal Investment Group plc consolidated financial statements " * 25, "pdf"

    monkeypatch.setattr(
        "value_investor.research.filings._fetch_ir_allowlist_body",
        fake_fetch,
    )
    result = refetch_ir_allowlist_filing_bodies(
        filings_dir,
        "DQ7A.IR",
        max_bodies=5,
    )
    assert int(result.get("retry_cleared") or 0) == 2
    assert result["attempted"] == 2
    assert int(result.get("skipped_unfetchable") or 0) == 0
    assert result["fetched"] >= 1


def test_fetch_filings_ir_allowlist_euro_depth_eg7_ir_builtins(tmp_path: Path):
    """Regression: EG7.IR parked IWB — fbdgroup.com FY2025 annual report + H1 2026 statement PDFs."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("EG7.IR", path=allowlist_path)
    assert len(rows) == 2
    assert all(row["source"] == "ir_allowlist" for row in rows)
    urls = [row["url"] for row in rows]
    assert any("2025_FBD_HOLDINGS_ANNUAL_REPORT.pdf" in url for url in urls)
    assert any("2026-half-year-results-statement.pdf" in url for url in urls)
    assert sum(1 for row in rows if row["period"] == "annual") == 1
    assert sum(1 for row in rows if row["period"] == "interim") == 1


def test_load_ir_url_allowlist_canonicalizes_eg7_ir_misattributed_c5h_url(tmp_path: Path):
    """Dead cairnhomes.com/investors hub misattributed to EG7.IR maps to FBD FY2025 annual report."""
    dead = "https://www.cairnhomes.com/investors/"
    live = _BUILTIN_IR_URLS["EG7.IR"][0]
    path = tmp_path / "ir.json"
    path.write_text(json.dumps({"urls": {"EG7.IR": [dead]}}), encoding="utf-8")
    mapping = load_ir_url_allowlist(path)
    assert live in mapping["EG7.IR"]
    assert dead not in mapping["EG7.IR"]
    cairn_cdn = _BUILTIN_IR_URLS["C5H.IR"][0]
    assert cairn_cdn not in mapping["EG7.IR"]
    rows = fetch_filings_ir_allowlist("EG7.IR", path=path)
    assert any(row["url"] == live for row in rows)


def test_parked_source_hunter_eg7_ir_euro_depth_has_fetchable_ir():
    """eng-20260910-03: EG7.IR has live fbdgroup.com FY2025 annual report + H1 2026 PDFs."""
    assert "EG7.IR" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("EG7.IR")
    assert len(rows) == 2
    assert any("2025_FBD_HOLDINGS_ANNUAL_REPORT.pdf" in row["url"] for row in rows)
    assert any("2026-half-year-results-statement.pdf" in row["url"] for row in rows)


def test_refetch_ir_allowlist_migrates_eg7_ir_dead_cairnhomes_url(tmp_path: Path, monkeypatch):
    """Indexed unfetchable EG7.IR cairnhomes hub row is rewritten to FBD FY2025 annual report PDF."""
    dead = "https://www.cairnhomes.com/investors/"
    live = _BUILTIN_IR_URLS["EG7.IR"][0]
    allowlist_path = tmp_path / "ir_urls.json"
    allowlist_path.write_text(json.dumps({"urls": {"EG7.IR": [live]}}), encoding="utf-8")
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    (filings_dir / "filings_index.json").write_text(
        json.dumps(
            {
                "filings": [
                    {
                        "id": "ir_91d81355c5e2a7d6",
                        "source": "ir_allowlist",
                        "headline": "IR allowlist document — https://www.cairnhomes.com/investors/",
                        "url": dead,
                        "period": "interim",
                        "has_body": False,
                        "unfetchable": True,
                        "unfetchable_reason": "ir_allowlist_fetch_failed",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    def fake_fetch(_row, *, ticker, company_name="", investegate_cache=None):
        return "FBD Holdings plc consolidated income statement gross written premium " * 20, "pdf"

    monkeypatch.setattr(
        "value_investor.research.filings._fetch_ir_allowlist_body",
        fake_fetch,
    )
    result = refetch_ir_allowlist_filing_bodies(
        filings_dir,
        "EG7.IR",
        max_bodies=5,
        allowlist_path=allowlist_path,
    )
    assert result["fetched"] == 1
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    row = saved["filings"][0]
    assert row["url"] == live
    assert row.get("unfetchable") is not True
    assert row["has_body"] is True


def test_fetch_filings_ir_allowlist_euro_stoxx50_san_pa_builtins(tmp_path: Path):
    """Regression: SAN.PA parked IWB — sanofi.com FY2025 20-F + HY2025 statutory PDFs."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("SAN.PA", path=allowlist_path)
    assert len(rows) == 3
    assert all(row["source"] == "ir_allowlist" for row in rows)
    urls = [row["url"] for row in rows]
    assert all("sanofi.com/assets/dotcom/content-app/publications" in url for url in urls)
    assert any("form-20-f-2025-en.pdf" in url for url in urls)
    assert any("Half-year-financial-report-2025.pdf" in url for url in urls)
    assert {row["period"] for row in rows} == {"annual", "interim"}


def test_parked_source_hunter_san_pa_euro_stoxx50_has_fetchable_ir():
    """eng-20260916-02: SAN.PA has live sanofi.com Form 20-F and HY2025 PDFs."""
    rows = fetch_filings_ir_allowlist("SAN.PA")
    assert len(rows) == 3
    urls = [row["url"] for row in rows]
    assert all("sanofi.com" in url for url in urls)
    for row in rows:
        body = fetch_filing_body(row["url"])
        assert body and len(body) > 5000


def test_fetch_filings_ir_allowlist_euro_stoxx50_nokia_he_builtins_eng_20261026_03(
    tmp_path: Path,
):
    """eng-20261026-03: NOKIA.HE unfetchable_iwb — ml-eu GlobeNewswire statutory PDFs."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("NOKIA.HE", path=allowlist_path)
    assert len(rows) == 3
    assert all(row["source"] == "ir_allowlist" for row in rows)
    urls = [row["url"] for row in rows]
    assert all("globenewswire.com/Resource/Download" in url for url in urls)
    assert any(url.endswith("nokia-in-2024-annual-report.pdf") for url in urls)
    assert any(url.endswith("nokia-in-2025-annual-report.pdf") for url in urls)
    assert any(url.endswith("nokia-corporation-report-q2-half-year-2026.pdf") for url in urls)
    assert {row["period"] for row in rows} == {"annual", "interim"}


def test_load_ir_url_allowlist_canonicalizes_nokia_he_bare_globenewswire_uuids(
    tmp_path: Path,
):
    """Bare ml-eu UUID Resource/Download URLs map to suffix statutory PDFs."""
    bare = "https://ml-eu.globenewswire.com/Resource/Download/b3e238ec-c204-4bb0-8531-e0802350d19e"
    live = _BUILTIN_IR_URLS["NOKIA.HE"][1]
    path = tmp_path / "ir.json"
    path.write_text(json.dumps({"urls": {"NOKIA.HE": [bare]}}), encoding="utf-8")
    mapping = load_ir_url_allowlist(path)
    assert live in mapping["NOKIA.HE"]
    assert bare not in mapping["NOKIA.HE"]


def test_parked_source_hunter_nokia_he_euro_stoxx50_has_fetchable_ir():
    """eng-20261026-03: NOKIA.HE has live ml-eu GlobeNewswire annual + H1 2026 PDFs."""
    assert "NOKIA.HE" not in PARKED_SOURCE_HUNTER_SKIP
    rows = fetch_filings_ir_allowlist("NOKIA.HE")
    assert len(rows) == 3
    annual_2025 = next(
        row
        for row in rows
        if row["period"] == "annual" and row["url"].endswith("nokia-in-2025-annual-report.pdf")
    )
    body = fetch_filing_body(annual_2025["url"])
    assert body and len(body) > 5000
    assert "Nokia in 2025" in body
    valid, reason = _validate_ir_allowlist_body_content(annual_2025, body, ticker="NOKIA.HE")
    assert valid, reason


def test_fetch_filings_ir_allowlist_cac40_sgo_pa_builtins(tmp_path: Path):
    """eng-20260924-01: SGO.PA FY2025 results PDF replaces bot-gated regulated-information hub."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("SGO.PA", path=allowlist_path)
    assert len(rows) == 2
    assert all(row["source"] == "ir_allowlist" for row in rows)
    urls = [row["url"] for row in rows]
    assert any("letter-to-shareholders-n102" in url for url in urls)
    assert any("CP_Resultats_2025_VA_t.pdf" in url for url in urls)
    assert not any("regulated-information" in url for url in urls)
    annual = next(row for row in rows if "CP_Resultats_2025_VA_t.pdf" in row["url"])
    assert annual["period"] == "annual"


def test_load_ir_url_allowlist_canonicalizes_sgo_pa_dead_regulated_information_hub(
    tmp_path: Path,
):
    """Dead saint-gobain.com regulated-information hub maps to FY2025 results PDF."""
    dead = "https://www.saint-gobain.com/en/finance/regulated-information"
    live = _BUILTIN_IR_URLS["SGO.PA"][1]
    path = tmp_path / "ir.json"
    path.write_text(json.dumps({"urls": {"SGO.PA": [dead]}}), encoding="utf-8")
    mapping = load_ir_url_allowlist(path)
    assert live in mapping["SGO.PA"]
    assert dead not in mapping["SGO.PA"]


def test_refetch_ir_allowlist_migrates_sgo_pa_regulated_information_hub(
    tmp_path: Path, monkeypatch
):
    """Indexed unfetchable SGO.PA hub row is rewritten to FY2025 results PDF."""
    dead = "https://www.saint-gobain.com/en/finance/regulated-information"
    live = _BUILTIN_IR_URLS["SGO.PA"][1]
    allowlist_path = tmp_path / "ir_urls.json"
    allowlist_path.write_text(
        json.dumps({"urls": {"SGO.PA": _BUILTIN_IR_URLS["SGO.PA"]}}), encoding="utf-8"
    )
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    (filings_dir / "filings_index.json").write_text(
        json.dumps(
            {
                "filings": [
                    {
                        "id": "ir_0cfd9d28fbf83154",
                        "source": "ir_allowlist",
                        "headline": "IR allowlist document — regulated-information",
                        "url": dead,
                        "period": "other",
                        "has_body": False,
                        "unfetchable": True,
                        "unfetchable_reason": "ir_allowlist_fetch_failed",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    def fake_fetch(_row, *, ticker, company_name="", investegate_cache=None):
        return (
            "Saint-Gobain Compagnie de Saint-Gobain consolidated financial statements "
            "2025 results operating income free cash flow " * 20,
            "pdf",
        )

    monkeypatch.setattr(
        "value_investor.research.filings._fetch_ir_allowlist_body",
        fake_fetch,
    )
    result = refetch_ir_allowlist_filing_bodies(
        filings_dir,
        "SGO.PA",
        company_name="Compagnie de Saint-Gobain S.A.",
        max_bodies=5,
        allowlist_path=allowlist_path,
    )
    assert result["attempted"] >= 1
    assert result["fetched"] >= 1
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    row = next(item for item in saved["filings"] if item["url"] == live)
    assert row.get("unfetchable") is not True
    assert row["has_body"] is True
    assert row["period"] == "annual"
    assert not any(str(item.get("url") or "").strip() == dead for item in saved["filings"])


def test_parked_source_hunter_sgo_pa_fy2025_results_pdf_fetches():
    """eng-20260924-01: live FY2025 results PDF passes IR allowlist body gate."""
    rows = fetch_filings_ir_allowlist("SGO.PA")
    pdf_row = next(row for row in rows if "CP_Resultats_2025_VA_t.pdf" in row["url"])
    body = _live_fetch_filing_body(pdf_row["url"])
    assert body and len(body) > 5000


def test_refetch_ir_allowlist_dedupes_sgo_pa_hub_migration_against_pdf_row(
    tmp_path: Path, monkeypatch
):
    """eng-20260924-03: migrated regulated-information hub must not duplicate FY2025 PDF row."""
    dead = "https://www.saint-gobain.com/en/finance/regulated-information"
    live = _BUILTIN_IR_URLS["SGO.PA"][1]
    letter = _BUILTIN_IR_URLS["SGO.PA"][0]
    allowlist_path = tmp_path / "ir_urls.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    (filings_dir / "filings_index.json").write_text(
        json.dumps(
            {
                "filings": [
                    {
                        "id": "ir_c7c3863fa89dcf46",
                        "source": "ir_allowlist",
                        "headline": "letter",
                        "url": letter,
                        "period": "other",
                        "has_body": True,
                    },
                    {
                        "id": "ir_0cfd9d28fbf83154",
                        "source": "ir_allowlist",
                        "headline": "hub",
                        "url": dead,
                        "period": "other",
                        "has_body": False,
                        "unfetchable": True,
                        "unfetchable_reason": "ir_allowlist_fetch_failed",
                    },
                    {
                        "id": "ir_ebe46a703b6e426a",
                        "source": "ir_allowlist",
                        "headline": "pdf",
                        "url": live,
                        "period": "annual",
                        "has_body": False,
                    },
                ]
            }
        ),
        encoding="utf-8",
    )

    def fake_fetch(row, *, ticker, company_name="", investegate_cache=None):
        return (
            "Saint-Gobain Compagnie de Saint-Gobain consolidated financial statements "
            "2025 results operating income free cash flow " * 20,
            "pdf",
        )

    monkeypatch.setattr(
        "value_investor.research.filings._fetch_ir_allowlist_body",
        fake_fetch,
    )
    result = refetch_ir_allowlist_filing_bodies(
        filings_dir,
        "SGO.PA",
        company_name="Compagnie de Saint-Gobain S.A.",
        max_bodies=5,
        allowlist_path=allowlist_path,
    )
    assert result["attempted"] >= 1
    assert result["fetched"] >= 1
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    pdf_urls = [
        str(item.get("url") or "")
        for item in saved["filings"]
        if live in str(item.get("url") or "")
    ]
    assert len(pdf_urls) == 1
    assert saved["summary"]["total"] == 2
    assert saved["summary"]["with_body"] == 2
    assert not any(dead in str(item.get("url") or "") for item in saved["filings"])


def test_parked_source_hunter_skip_san_pa_euro_stoxx50():
    """eng-20260916-02: leftover IWB is WAF-gated Euronext product press release."""
    assert "SAN.PA" in PARKED_SOURCE_HUNTER_SKIP
    reason = PARKED_SOURCE_HUNTER_SKIP["SAN.PA"]
    assert "google_news_euro" in reason
    assert "live.euronext.com" in reason
    assert "ir_allowlist" in reason


def test_parked_source_hunter_skip_sap_de_euro_depth():
    """eng-20260910-02: SAP.DE leftover IWB is bot-gated IR hub; SEC filings already bodied."""
    assert "SAP.DE" in PARKED_SOURCE_HUNTER_SKIP
    reason = PARKED_SOURCE_HUNTER_SKIP["SAP.DE"]
    assert "bot-gated" in reason
    assert "403" in reason
    assert "20-F" in reason
    assert "sec_edgar" in reason
    rows = fetch_filings_ir_allowlist("SAP.DE")
    assert len(rows) == 1
    assert "financial-documents.html" in rows[0]["url"]


def test_parked_source_hunter_skip_bpt_ax_asx200():
    """eng-20260916-06: BPT.AX leftover IWB is misattributed Investegate RNS, not missing ASX filings."""
    assert "BPT.AX" in PARKED_SOURCE_HUNTER_SKIP
    reason = PARKED_SOURCE_HUNTER_SKIP["BPT.AX"]
    assert "Investegate" in reason
    assert "Bridgepoint" in reason
    assert "Markit" in reason or "ASX" in reason
    assert fetch_filings_ir_allowlist("BPT.AX") == []


def test_parked_source_hunter_bpt_ax_asx200_leftover_is_bridgepoint_rns(monkeypatch):
    """eng-20260916-06: sample leftover Investegate row is Bridgepoint buyback RNS, not Beach Energy.

    Live Investegate/Markit fetches flake in CI; keep the attribution regression via mocked bodies.
    """
    leftover_url = (
        "https://www.investegate.co.uk/announcement/rns/"
        "bridgepoint-group-reg-s---bpt/transaction-in-own-shares/9443330"
    )
    markit_annual = (
        "https://asx.api.markitdigital.com/asx-research/1.0/file/2924-03118435-2A1687904"
    )
    investegate_html = (
        "<!DOCTYPE html><html><body><article>"
        "<h1>Transaction in Own Shares</h1>"
        "<p>Bridgepoint Group plc (the &quot;Company&quot;) announces that it has "
        "purchased the following number of its ordinary shares.</p><pre>"
        + (
            "J.P.Morgan Securities plc 2026-02-23 08:06:24 413 260.4000 XLON "
            "05003050000000116-E0QO3HTPtWiI\n" * 40
        )
        + "</pre><p>The Company will hold the purchased shares in treasury.</p>"
        "</article></body></html>"
    )
    import pymupdf

    pdf_doc = pymupdf.open()
    line_no = 0
    for _ in range(3):
        page = pdf_doc.new_page()
        page.insert_text((72, 72), "Beach Energy Limited Annual Report 2025")
        for idx in range(70):
            page.insert_text(
                (72, 100 + idx * 10),
                f"Beach Energy statutory financial statements line {line_no}",
            )
            line_no += 1
    markit_pdf = pdf_doc.tobytes()
    pdf_doc.close()

    def fake_http_get(url, headers=None, timeout=60):
        if "investegate.co.uk" in url:
            return investegate_html.encode("utf-8")
        if "markitdigital.com" in url:
            return markit_pdf
        raise AssertionError(f"unexpected url {url}")

    monkeypatch.setattr("value_investor.research.filings._http_get", fake_http_get)

    body = fetch_filing_body(leftover_url)
    assert body and len(body) > 1000
    assert "bridgepoint-group-reg-s---bpt" in leftover_url
    assert "Beach Energy" not in body
    assert "XLON" in body or "J.P.Morgan" in body

    statutory = fetch_filing_body(markit_annual)
    assert statutory and len(statutory) > 5000
    assert "Beach Energy" in statutory


def test_parked_source_hunter_skip_abi_br_euro_depth():
    """eng-20260909-01: re-hunt — leftover IWB is 6-K cover HTML; ab-inbev IR is JS-only."""
    assert "ABI.BR" in PARKED_SOURCE_HUNTER_SKIP
    reason = PARKED_SOURCE_HUNTER_SKIP["ABI.BR"]
    assert "6-K" in reason
    assert "substantiveness" in reason
    assert "age-gated" in reason
    assert "20-F" in reason
    assert "EX-99.1" in reason
    rows = fetch_filings_ir_allowlist("ABI.BR")
    assert rows
    assert all("sec.gov/Archives/edgar/data/1668717" in row["url"] for row in rows)
    assert any(row["url"].endswith("d175040d6k.htm") for row in rows)


def test_abi_br_leftover_6k_cover_fails_substantiveness_gate(monkeypatch):
    """eng-20260909-01: ABI.BR indexed-without-body row is Jul 2026 HY 6-K cover HTML."""
    cover_html = """
    <html><body>
    <div>FORM 6-K REPORT OF FOREIGN PRIVATE ISSUER</div>
    <p>Item 1 — Press release dated July 30, 2026.</p>
    <p>Exhibit 99.1 — Press release is attached hereto and incorporated by reference.</p>
    <p>101.INS XBRL Instance Document — tags embedded within the Inline XBRL document.</p>
    <p>104 Cover Page Interactive Data File (formatted as Inline XBRL).</p>
    <p>SIGNATURE Pursuant to the requirements of the Securities Exchange Act of 1934,
    ANHEUSER-BUSCH INBEV SA/NV By: /s/ Name Title Date: July 30, 2026</p>
    </body></html>
    """

    def fake_http_get(url, headers=None, timeout=60):
        if url.endswith("d175040d6k.htm"):
            return cover_html.encode("utf-8")
        if url.endswith("0001193125-26-326285-index.htm"):
            return b'<html><body><a href="d175040d6k.htm">6-K</a></body></html>'
        raise AssertionError(f"unexpected url {url}")

    monkeypatch.setattr("value_investor.research.filings._http_get", fake_http_get)
    body = fetch_filing_body(
        "https://www.sec.gov/Archives/edgar/data/1668717/000119312526326285/d175040d6k.htm"
    )
    assert body is None


def test_ldos_acquisition_8k_primary_fails_substantiveness_gate(monkeypatch):
    """eng-20260907-06: LDOS Mar 2026 Entrust acquisition-closing 8-K primary is below gate."""
    cover_html = """
    <html><body>
    <div>FORM 8-K CURRENT REPORT</div>
    <p>Item 2.01 Completion of Acquisition or Disposition of Assets.</p>
    <p>Item 7.01 Regulation FD Disclosure.</p>
    <p>On March 30, 2026, the Company issued a press release announcing the closing of the
    Transaction. The press release is attached as Exhibit 99.1 to this Current Report on
    Form 8-K and is incorporated into this Item 7.01 by reference.</p>
    <p>Item 9.01 Financial Statements and Exhibits.</p>
    <p>(d) Exhibits. Exhibit 99.1 — Press Release, dated March 30, 2026.</p>
    <p>Exhibit 104 Cover Page Interactive Data File (embedded within the Inline XBRL document).</p>
    <p>SIGNATURE Pursuant to the requirements of the Securities Exchange Act of 1934,
    LEIDOS HOLDINGS, INC. By: /s/ Henrique B. Canarim Henrique B. Canarim
    Corporate Secretary Date: March 30, 2026</p>
    </body></html>
    """

    def fake_http_get(url, headers=None, timeout=60):
        if url.endswith("d112441d8k.htm"):
            return cover_html.encode("utf-8")
        if url.endswith("0001193125-26-130304-index.htm"):
            return b'<html><body><a href="d112441d8k.htm">8-K</a></body></html>'
        raise AssertionError(f"unexpected url {url}")

    monkeypatch.setattr("value_investor.research.filings._http_get", fake_http_get)
    body = fetch_filing_body(
        "https://www.sec.gov/Archives/edgar/data/1336920/000119312526130304/d112441d8k.htm"
    )
    assert body is None


def test_fico_item202_8k_primary_fails_substantiveness_gate(monkeypatch):
    """eng-20260907-04: FICO Jul 2025 Item 2.02 earnings-release 8-K primary is cover-only."""
    cover_html = """
    <html><body>
    <div>FORM 8-K CURRENT REPORT</div>
    <p>Item 2.02 Results of Operations and Financial Condition.</p>
    <p>On July 30, 2025, Fair Isaac Corporation issued a press release. A copy of the
    press release is attached as Exhibit 99.1 to this Current Report on Form 8-K.</p>
    <p>Item 9.01 Financial Statements and Exhibits.</p>
    <p>(d) Exhibits. Exhibit 99.1 — Press release dated July 30, 2025.</p>
    <p>101.INS XBRL Instance Document — tags embedded within the Inline XBRL document.</p>
    <p>104 Cover Page Interactive Data File (formatted as Inline XBRL).</p>
    <p>SIGNATURES Pursuant to the requirements of the Securities Exchange Act of 1934,
    FAIR ISAAC CORPORATION By: /s/ STEVEN HOLDEN Steven Holden Senior Vice President and
    Chief Financial Officer Date: July 30, 2025</p>
    </body></html>
    """

    def fake_http_get(url, headers=None, timeout=60):
        if url.endswith("fico-20250730.htm"):
            return cover_html.encode("utf-8")
        if url.endswith("0000814547-25-000024-index.htm"):
            return b'<html><body><a href="fico-20250730.htm">8-K</a></body></html>'
        raise AssertionError(f"unexpected url {url}")

    monkeypatch.setattr("value_investor.research.filings._http_get", fake_http_get)
    body = fetch_filing_body(
        "https://www.sec.gov/Archives/edgar/data/814547/000081454725000024/fico-20250730.htm"
    )
    assert body is None


def test_intu_item901_8k_primary_fails_substantiveness_gate(monkeypatch):
    """eng-20260907-05: INTU Nov 2025 Item 9.01 8-K primary is cover-only below substantiveness gate."""
    cover_html = """
    <html><body>
    <div>FORM 8-K CURRENT REPORT</div>
    <p>Item 8.01 Other Events.</p>
    <p>Item 9.01 Financial Statements and Exhibits.</p>
    <p>Exhibit 99.01 — Condensed consolidated financial statements.</p>
    <p>101.INS XBRL Instance Document — tags embedded within the Inline XBRL document.</p>
    <p>104 Cover Page Interactive Data File (formatted as Inline XBRL).</p>
    <p>SIGNATURES Pursuant to the requirements of the Securities Exchange Act of 1934,
    INTUIT INC. By: /s/ SANDEEP S. AUJLA Sandeep S. Aujla Executive Vice President and
    Chief Financial Officer Date: November 20, 2025</p>
    </body></html>
    """

    def fake_http_get(url, headers=None, timeout=60):
        if url.endswith("intu-20251120.htm"):
            return cover_html.encode("utf-8")
        if url.endswith("0000896878-25-000050-index.htm"):
            return b'<html><body><a href="intu-20251120.htm">8-K</a></body></html>'
        raise AssertionError(f"unexpected url {url}")

    monkeypatch.setattr("value_investor.research.filings._http_get", fake_http_get)
    body = fetch_filing_body(
        "https://www.sec.gov/Archives/edgar/data/896878/000089687825000050/intu-20251120.htm"
    )
    assert body is None


def test_tsn_segment_recast_8k_primary_fails_substantiveness_gate(monkeypatch):
    """eng-20260907-08: TSN Jun 2026 Item 8.01 segment-recast 8-K primary is below gate."""
    cover_html = """
    <html><body>
    <ix:header><ix:hidden>dei:EntityRegistrantName TYSON FOODS, INC.</ix:hidden></ix:header>
    <div>FORM 8-K CURRENT REPORT</div>
    <p>Item 8.01 Other Events.</p>
    <p>On June 9, 2026, Tyson Foods, Inc. filed this Current Report on Form 8-K to recast
    certain previously reported amounts to conform with segment reporting changes made to
    align our segments with how we manage our business, with respect to the financial
    information contained in our Annual Report on Form 10-K for the year ended
    September 27, 2025. In February 2026, we announced that commencing in the first quarter
    of fiscal 2026, the Company no longer allocates corporate expenses and amortization to
    our segments. The recast information is presented in Exhibit 99.1 to this Form 8-K,
    which is incorporated herein by reference.</p>
    <p>Updates, where applicable, to Part I, Item 1. Business, Item 1A. Risk Factors,
    Item 7. Management's Discussion and Analysis of Financial Condition and Results of
    Operations, Part II, Item 8. Financial Statements and Supplementary Data, and Part IV,
    Financial Statement Schedule from Tyson Foods, Inc. Annual Report on Form 10-K for the
    year ended September 27, 2025, as filed with the Securities and Exchange Commission on
    November 10, 2025.</p>
    <p>Item 9.01 Financial Statements and Exhibits.</p>
    <p>(d) Exhibits. Exhibit 99.1 — Recast financial information. Exhibit 104 — Cover Page
    Interactive Data File formatted in iXBRL.</p>
    <p>SIGNATURE Pursuant to the requirements of the Securities Exchange Act of 1934,
    TYSON FOODS, INC. By: /s/ Curt T. Calaway Date: June 9, 2026</p>
    </body></html>
    """

    def fake_http_get(url, headers=None, timeout=60):
        if url.endswith("tsn-20260609.htm"):
            return cover_html.encode("utf-8")
        if url.endswith("0000100493-26-000032-index.htm"):
            return b'<html><body><a href="tsn-20260609.htm">8-K</a></body></html>'
        raise AssertionError(f"unexpected url {url}")

    monkeypatch.setattr("value_investor.research.filings._http_get", fake_http_get)
    body = fetch_filing_body(
        "https://www.sec.gov/Archives/edgar/data/100493/000010049326000032/tsn-20260609.htm"
    )
    assert body is None


def test_lmt_pension_8k_primary_fails_substantiveness_gate(monkeypatch):
    """eng-20260907-07: LMT Dec 2025 Item 8.01 pension buy-out 8-K primary is below gate."""
    cover_html = """
    <html><body>
    <ix:header><ix:hidden>dei:EntityRegistrantName LOCKHEED MARTIN CORPORATION</ix:hidden></ix:header>
    <div>FORM 8-K CURRENT REPORT</div>
    <p>Item 8.01 Other Events.</p>
    <p>On December 16, 2025, Lockheed Martin Corporation executed buy-out conversions of group
    annuity contracts previously purchased using assets from certain defined benefit pension plans.
    The conversions result in the transfer of approximately $900 million of gross pension
    obligations from the plans to certain insurance companies with no additional costs or funding
    contributions required by Lockheed Martin. Upon completion, the insurance companies legally
    assumed the pension obligations for approximately 9,000 U.S. retirees and beneficiaries.
    The Company expects to recognize a non-cash, non-operating pretax settlement charge of
    approximately $480 million in the fourth quarter of 2025.</p>
    <p>Forward Looking Statements</p>
    <p>See Management\u2019s Discussion and Analysis of Financial Condition and Results of Operations
    and Risk Factors in the Company\u2019s most recent Annual Report on Form 10-K and subsequent
    quarterly reports on Form 10-Q. The Company\u2019s filings may be accessed through the Investor
    Relations page of its website, www.lockheedmartin.com/investor, or through the website
    maintained by the SEC at www.sec.gov. Except where required by applicable law, the Company
    expressly disclaims a duty to provide updates to forward-looking statements after the date
    of this Form 8-K to reflect subsequent events, changed circumstances, changes in expectations,
    or the estimates and assumptions associated with them. The forward-looking statements in this
    Form 8-K are intended to be subject to the safe harbor protection provided by the federal
    securities laws.</p>
    <p>SIGNATURE Pursuant to the requirements of the Securities Exchange Act of 1934,
    LOCKHEED MARTIN CORPORATION By: /s/ John E. Stevens Date: December 18, 2025</p>
    </body></html>
    """

    def fake_http_get(url, headers=None, timeout=60):
        if url.endswith("lmt-20251218.htm"):
            return cover_html.encode("utf-8")
        if url.endswith("0000936468-25-000057-index.htm"):
            return b'<html><body><a href="lmt-20251218.htm">8-K</a></body></html>'
        raise AssertionError(f"unexpected url {url}")

    monkeypatch.setattr("value_investor.research.filings._http_get", fake_http_get)
    body = fetch_filing_body(
        "https://www.sec.gov/Archives/edgar/data/936468/000093646825000057/lmt-20251218.htm"
    )
    assert body is None


def test_crh_mine_safety_8k_primary_fails_substantiveness_gate(monkeypatch):
    """eng-20260907-03: CRH Mar/Apr 2026 mine-safety 8-K primaries extract below 1,200 chars."""
    mine_safety_html = """
    <html><body>
    <ix:header><ix:hidden>us-gaap:EntityRegistrantName 2026-03-04</ix:hidden></ix:header>
    <div>FORM 8-K CURRENT REPORT</div>
    <p>Item 1.04 Mine Safety — Reporting of Shutdowns and Patterns of Violations.</p>
    <p>On February 18, 2026, a subsidiary of CRH plc, APAC-Kansas, Inc., received a
    Section 107(a) imminent danger order issued by the Mine Safety and Health Administration
    at its Harrisonville Quarry in Harrisonville, Missouri. The order stated that three
    employees were observed conducting maintenance work without wearing fall protection.
    The mine manager immediately withdrew the employees and MSHA terminated the order.</p>
    </body></html>
    """

    def fake_http_get(url, headers=None, timeout=60):
        if url.endswith("crh-20260304.htm"):
            return mine_safety_html.encode("utf-8")
        if url.endswith("0001628280-26-014635-index.htm"):
            return b'<html><body><a href="crh-20260304.htm">8-K</a></body></html>'
        raise AssertionError(f"unexpected url {url}")

    monkeypatch.setattr("value_investor.research.filings._http_get", fake_http_get)
    body = fetch_filing_body(
        "https://www.sec.gov/Archives/edgar/data/849395/000162828026014635/crh-20260304.htm"
    )
    assert body is None


def test_bxp_iwb_beximco_investegate_refetch_rejects_period_mismatch():
    """eng-20260907-02: AIM epic BXP collision bodies fail refetch gate for sp500 BXP, Inc."""
    beximco_body = (
        "Beximco Pharmaceuticals Limited (AIM Symbol: BXP) Q3 Financial Results. "
        "Nine months ended 31 March 2024 with net revenue up 13.1%. "
        "The Company also published full year results guidance for FY2024." + ("x" * 220)
    )
    for headline in ("Q3 Financial Results", "Financial Results for the First Quarter"):
        row = {
            "headline": headline,
            "period": "interim",
            "url": (
                "https://www.investegate.co.uk/announcement/rns/"
                "beximco-pharmaceuticals-limited--bxp/q3-financial-results/8163136"
            ),
        }
        valid, reason = _validate_rns_filing_body_content(
            row,
            beximco_body,
            company_name="BXP, Inc.",
            ticker="BXP",
        )
        assert valid is False
        assert reason == "period_mismatch"


def test_compose_filing_body_preserves_ir_deck_tail_beyond_lead_cut():
    """eng-20260912-02: sub-80k IR decks must keep late-slide pension/FCF lines."""
    tail = (
        "Profit to Cash Conversion and Free Cash Flow\n"
        "Adjusted cash flow 348 451\n"
        "Net cash interest paid (excluding lease interest) (34) (18)\n"
        "Adjusted cash tax2 (62) (105)\n"
        "Pension funding (65) (3)\n"
        "Free cash flow 187 325\n"
    )
    full = ("Studios revenue bridge narrative " * 900)[:28000] + tail
    text = _compose_filing_body_with_depth_sections(full)
    assert text is not None
    assert "Pension funding (65) (3)" in text
    assert "Free cash flow 187 325" in text
    assert not text.rstrip().endswith("Pension fundin")


def test_ir_allowlist_row_needs_body_refetch_detects_28k_cut(tmp_path: Path):
    filings_dir = tmp_path / "filings"
    bodies_dir = filings_dir / "bodies"
    bodies_dir.mkdir(parents=True)
    body_path = bodies_dir / "ir_cut.txt"
    body_path.write_text(
        ("x" * (_PDF_DEPTH_LEAD_CHARS - 15))
        + "Profit to Cash Conversion and Free Cash Flow\n"
        + "Adjusted cash tax2 (62) (105)\n"
        + "Pension fundin",
        encoding="utf-8",
    )
    row = {
        "id": "ir_cut",
        "source": "ir_allowlist",
        "has_body": True,
        "body_path": str(body_path),
        "url": "https://www.itvplc.com/example.pdf",
    }
    assert _ir_allowlist_row_needs_body_refetch(row, bodies_dir) is True


def test_parse_ir_adjusted_cash_flow_bridge_itv_slide():
    from value_investor.research.filings import parse_ir_adjusted_cash_flow_bridge

    body = (
        "Profit to Cash Conversion and Free Cash Flow\n"
        "Twelve months to 31 December 2025\n"
        "Adjusted cash flow 348 451\n"
        "Net cash interest paid (excluding lease interest) (34) (18)\n"
        "Adjusted cash tax2 (62) (105)\n"
        "Pension funding (65) (3)\n"
        "Free cash flow 187 325\n"
    )
    parsed = parse_ir_adjusted_cash_flow_bridge(body)
    assert parsed is not None
    assert parsed["bridge_type"] == "adjusted_cash_flow_bridge"
    by_label = {line["label"]: line["amount_millions"] for line in parsed["lines"]}
    assert by_label["free_cash_flow_current"] == 187.0
    assert by_label["pension_funding_current"] == -65.0


def test_eng_20260914_03_itv_profit_to_cash_and_dividend_parsers():
    """eng-20260914-03: IR decks yield profit-to-cash, segment, and dividend policy metrics."""
    from value_investor.research.filings import (
        parse_ir_dividend_policy,
        parse_ir_profit_to_cash_bridge,
        parse_ir_segment_revenue_splits,
    )

    body = (
        "Dividend: the Board has proposed a final dividend of 3.3p, giving an\n"
        "ordinary dividend of 5.0p per share in line with last year, c.£190m, for the full year 2025\n"
        "ITV STUDIOS\n"
        "Studios UK 989 868 14 4\n"
        "Studios US 310 391 (21) (18)\n"
        "International 434 380 14 11\n"
        "Global Partnerships 397 399 (1) 2\n"
        "Total Studios revenue1 2,130 2,038 5 1\n"
        "Profit to Cash Conversion and Free Cash Flow\n"
        "Adjusted EBITA 534 542\n"
        "Working capital movement (196) (144)\n"
        "Adjustment for production tax credits 26 62\n"
        "Depreciation 48 47\n"
        "Share-based compensation 16 18\n"
        "Acquisition of property, plant and equipment and intangible assets1 (54) (49)\n"
        "Lease liability payments (including lease interest) (26) (25)\n"
        "Adjusted cash flow 348 451\n"
        "Profit to cash ratio 65% 83%\n"
        "Adjusted cash flow 348 451\n"
        "Net cash interest paid (excluding lease interest) (34) (18)\n"
        "Adjusted cash tax2 (62) (105)\n"
        "Pension funding (65) (3)\n"
        "Free cash flow 187 325\n"
    )
    profit_to_cash = parse_ir_profit_to_cash_bridge(body)
    assert profit_to_cash is not None
    assert profit_to_cash["bridge_type"] == "profit_to_cash_bridge"
    assert profit_to_cash["parse_confidence"] == "high"
    by_label = {line["label"]: line["amount_millions"] for line in profit_to_cash["lines"]}
    assert by_label["adjusted_cash_flow_current"] == 348.0
    assert by_label["free_cash_flow_current"] == 187.0
    assert profit_to_cash["derived"]["profit_to_cash_ratio_current_pct"] == 65.0

    segments = parse_ir_segment_revenue_splits(body)
    assert segments is not None
    assert segments["split_type"] == "total_studios_revenue"
    names = {row["segment"] for row in segments["segments"]}
    assert names == {"Studios UK", "Studios US", "International", "Global Partnerships"}

    dividend = parse_ir_dividend_policy(body)
    assert dividend is not None
    assert dividend["ordinary_dividend_pence"] == 5.0
    assert dividend["final_dividend_pence"] == 3.3
    assert dividend["proposed_cash_millions"] == 190.0


def test_eng_20260914_03_ir_validation_rejects_truncated_fcf_bridge():
    """eng-20260914-03: truncated IR PDF extracts fail validation so alternates/refetch run."""
    import hashlib

    from value_investor.research.filings import _validate_ir_allowlist_body_content

    url = (
        "https://www.itvplc.com/~/media/Files/I/ITV-PLC-V2/"
        "ITV%20Plc%202025%20FY%20Results%20Presentation.pdf"
    )
    row_id = f"ir_{hashlib.sha256(url.encode('utf-8')).hexdigest()[:16]}"
    row = {
        "id": row_id,
        "url": url,
        "headline": "IR allowlist document — ITV-Plc-2025-FY-Results-Presentation.pdf",
        "period": "annual",
    }
    truncated = ("ITV plc Full Year Results 2025 presentation FY Results\n" * 12) + (
        "Profit to Cash Conversion and Free Cash Flow\n"
        "Adjusted cash flow 348 451\n"
        "Net cash interest paid (excluding lease interest) (34) (18)\n"
        "Adjusted cash tax2 (62) (105)\n"
        "Pension fundin"
    )
    valid, reason = _validate_ir_allowlist_body_content(row, truncated, ticker="ITV.L")
    assert valid is False
    assert reason == "incomplete_fcf_bridge"


def test_eng_20260914_03_fetch_ir_allowlist_body_rejects_truncated_then_alternate(
    monkeypatch,
):
    """eng-20260914-03: truncated ITV PDF extract is rejected; full alternate parser is kept."""
    import hashlib

    url = (
        "https://www.itvplc.com/~/media/Files/I/ITV-PLC-V2/"
        "ITV%20Plc%202025%20FY%20Results%20Presentation.pdf"
    )
    row_id = f"ir_{hashlib.sha256(url.encode('utf-8')).hexdigest()[:16]}"
    row = {
        "id": row_id,
        "source": "ir_allowlist",
        "headline": "IR allowlist document — ITV-Plc-2025-FY-Results-Presentation.pdf",
        "url": url,
        "period": "annual",
    }
    truncated = ("ITV plc Full Year Results 2025 presentation FY Results\n" * 12) + (
        "Profit to Cash Conversion and Free Cash Flow\n"
        "Adjusted cash flow 348 451\n"
        "Net cash interest paid (excluding lease interest) (34) (18)\n"
        "Adjusted cash tax2 (62) (105)\n"
        "Pension fundin"
    )
    full_body = ("ITV plc Full Year Results 2025 presentation FY Results\n" * 12) + (
        "Profit to Cash Conversion and Free Cash Flow\n"
        "Adjusted EBITA 534 542\n"
        "Working capital movement (196) (144)\n"
        "Depreciation 48 47\n"
        "Share-based compensation 16 18\n"
        "Acquisition of property, plant and equipment and intangible assets1 (54) (49)\n"
        "Lease liability payments (including lease interest) (26) (25)\n"
        "Adjusted cash flow 348 451\n"
        "Profit to cash ratio 65% 83%\n"
        "Adjusted cash flow 348 451\n"
        "Net cash interest paid (excluding lease interest) (34) (18)\n"
        "Adjusted cash tax2 (62) (105)\n"
        "Pension funding (65) (3)\n"
        "Free cash flow 187 325\n" + ("z" * 300)
    )

    monkeypatch.setattr(
        "value_investor.research.filings.fetch_filing_body",
        lambda _url: truncated,
    )
    monkeypatch.setattr(
        "value_investor.research.filings._fetch_ir_pdf_alternate_candidates",
        lambda _url: [],
    )
    monkeypatch.setattr(
        "value_investor.research.filings.fetch_filings_investegate_company",
        lambda **kwargs: [],
    )

    body, source = _fetch_ir_allowlist_body(
        row,
        ticker="ITV.L",
        company_name="ITV plc",
        investegate_cache=[],
    )
    assert body is None
    assert source is None

    monkeypatch.setattr(
        "value_investor.research.filings._fetch_ir_pdf_alternate_candidates",
        lambda _url: [(full_body, "pymupdf")],
    )
    body, source = _fetch_ir_allowlist_body(
        row,
        ticker="ITV.L",
        company_name="ITV plc",
        investegate_cache=[],
    )
    assert body == full_body
    assert source == "pdf_pymupdf"


def test_eng_20260914_03_extract_ir_presentation_metrics_itv_structured(tmp_path: Path):
    from value_investor.research.filings import extract_ir_presentation_metrics

    filings_dir = tmp_path / "filings"
    bodies_dir = filings_dir / "bodies"
    bodies_dir.mkdir(parents=True)
    body_id = "ir_itv_fy25"
    body = (
        "ordinary dividend of 5.0p per share c.£190m\n"
        "Studios UK 989 868\n"
        "Total Studios revenue1 2,130 2,038\n"
        "Profit to Cash Conversion and Free Cash Flow\n"
        "Adjusted EBITA 534 542\n"
        "Working capital movement (196) (144)\n"
        "Depreciation 48 47\n"
        "Share-based compensation 16 18\n"
        "Acquisition of property, plant and equipment and intangible assets1 (54) (49)\n"
        "Lease liability payments (including lease interest) (26) (25)\n"
        "Adjusted cash flow 348 451\n"
        "Profit to cash ratio 65% 83%\n"
        "Adjusted cash flow 348 451\n"
        "Net cash interest paid (excluding lease interest) (34) (18)\n"
        "Adjusted cash tax2 (62) (105)\n"
        "Pension funding (65) (3)\n"
        "Free cash flow 187 325\n"
    )
    body_path = bodies_dir / f"{body_id}.txt"
    body_path.write_text(body, encoding="utf-8")
    (filings_dir / "filings_index.json").write_text(
        json.dumps(
            {
                "filings": [
                    {
                        "id": body_id,
                        "source": "ir_allowlist",
                        "headline": "ITV FY2025 results presentation",
                        "period": "annual",
                        "has_body": True,
                        "body_path": str(body_path),
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    sources_dir = tmp_path / "sources"
    sources_dir.mkdir()
    metrics = extract_ir_presentation_metrics(
        filings_dir,
        "ITV.L",
        sources_dir=sources_dir,
    )
    assert metrics["bridge_count"] >= 1
    assert metrics["segment_split_count"] >= 1
    assert metrics["dividend_policy_count"] == 1
    bridge_types = {row["bridge_type"] for row in metrics["bridges"]}
    assert "profit_to_cash_bridge" in bridge_types
    saved = json.loads((sources_dir / "ir_presentation_metrics.json").read_text(encoding="utf-8"))
    assert saved["dividend_policy"][0]["ordinary_dividend_pence"] == 5.0


def test_eng_20260915_03_parse_ir_grafton_free_cash_flow_bridge_in_memory():
    from value_investor.research.filings import parse_ir_grafton_free_cash_flow_bridge

    body = (
        "Free Cash Flow   \n 2025  \n£’m \n \n2024  \n£’m \n     \n"
        "Cash generated from operations  310.3  298.3 \n"
        "Replacement capital expenditure  (21.5)  (23.9) \n"
        "Interest paid  (24.3)  (22.5) \n"
        "Free cash flow  168.3  178.2 \n"
        "Adjusted Return on Capital Employed   \n"
    )
    parsed = parse_ir_grafton_free_cash_flow_bridge(body)
    assert parsed is not None
    assert parsed["bridge_type"] == "management_free_cash_flow_bridge"
    assert parsed["derived"]["total_fcf_millions"] == 168.3


def test_eng_20260915_03_parse_ir_mgns_cash_flow_bridge_in_memory():
    from value_investor.research.filings import parse_ir_mgns_cash_flow_bridge

    body = (
        "4. Cash flow. Operating cash flow was an inflow of £195.9m. \n"
        " FY 2025 FY 2024 \n"
        "Operating cash flow  195.9 134.8 \n"
        "Income taxes paid (48.3) (43.9) \n"
        "Free cash flow 161.5 107.0 \n"
        "5. Net cash. Net cash at 31 December 2025 was £531.2m \n"
    )
    parsed = parse_ir_mgns_cash_flow_bridge(body)
    assert parsed is not None
    assert parsed["bridge_type"] == "management_cash_flow_bridge"
    assert parsed["derived"]["total_fcf_millions"] == 161.5


def test_eng_20260915_03_parse_ir_management_fcf_definitions_in_memory():
    from value_investor.research.filings import parse_ir_management_fcf_definitions

    body = (
        "• 'Free cash flow' is the movement in adjusted net debt excluding dividends. \n"
        "• Free cash flow is cash generated from operations less replacement capital expenditure. \n"
    )
    metrics = {row["metric"] for row in parse_ir_management_fcf_definitions(body)}
    assert "free_cash_flow" in metrics


def test_eng_20260915_03_extract_ir_presentation_metrics_gftu_and_mgns(tmp_path: Path):
    from value_investor.research.filings import extract_ir_presentation_metrics

    fixtures: tuple[tuple[str, str, Path, str, str], ...] = (
        (
            "GFTU.L",
            "management_free_cash_flow_bridge",
            "ir_gftu",
            Path("docs/data/research/GFTU.L/sources/filings/bodies/ir_c6a7de8af8b2c4c5.txt"),
            "annual",
        ),
        (
            "MGNS.L",
            "management_cash_flow_bridge",
            "ir_mgns",
            Path("docs/data/research/MGNS.L/sources/filings/bodies/ir_d4b902cce4638393.txt"),
            "annual",
        ),
    )
    for ticker, expected_bridge, body_id, fixture, period in fixtures:
        if not fixture.is_file():
            pytest.skip(f"{fixture} not present")
        filings_dir = tmp_path / ticker / "filings"
        bodies_dir = filings_dir / "bodies"
        bodies_dir.mkdir(parents=True)
        body_path = bodies_dir / f"{body_id}.txt"
        body_path.write_text(fixture.read_text(encoding="utf-8"), encoding="utf-8")
        (filings_dir / "filings_index.json").write_text(
            json.dumps(
                {
                    "filings": [
                        {
                            "id": body_id,
                            "source": "ir_allowlist",
                            "headline": f"IR allowlist document — {body_id}",
                            "period": period,
                            "has_body": True,
                            "body_path": str(body_path),
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )
        sources_dir = tmp_path / ticker / "sources"
        sources_dir.mkdir(parents=True)
        metrics = extract_ir_presentation_metrics(
            filings_dir,
            ticker,
            sources_dir=sources_dir,
        )
        assert metrics["bridge_count"] >= 1
        assert metrics["dividend_policy_count"] >= 1
        assert (sources_dir / "ir_presentation_metrics.json").exists()
        assert any(row["bridge_type"] == expected_bridge for row in metrics["bridges"])


def test_fetch_filings_ir_allowlist_mgns_l(tmp_path: Path):
    """MGNS.L IR results decks are allowlisted for cash-flow bridge gap-fill."""
    allowlist_path = tmp_path / "empty_ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    mapping = load_ir_url_allowlist(allowlist_path)
    assert "MGNS.L" in mapping
    assert len(mapping["MGNS.L"]) >= 4

    rows = fetch_filings_ir_allowlist("MGNS.L", path=allowlist_path)
    assert len(rows) >= 4
    assert all(row["source"] == "ir_allowlist" for row in rows)
    assert all("cloudfront.net/pdfs" in row["url"] for row in rows)
    periods = {row["period"] for row in rows}
    assert "annual" in periods
    assert "other" in periods
    assert any("HY26" in row["url"] or "HY2026" in row["url"] for row in rows)


def test_refetch_ir_allowlist_filing_bodies_refetches_truncated_itv_body(
    tmp_path: Path, monkeypatch
):
    """eng-20260912-02: refetch replaces 28k-cut IR bodies with full presentation extract."""
    allowlist_path = tmp_path / "empty_ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")
    filings_dir = tmp_path / "filings"
    bodies_dir = filings_dir / "bodies"
    bodies_dir.mkdir(parents=True)

    rows = fetch_filings_ir_allowlist("ITV.L", path=allowlist_path)
    fy_url = next(row["url"] for row in rows if row["period"] == "annual" and "2025" in row["url"])
    import hashlib

    digest = hashlib.sha256(fy_url.encode("utf-8")).hexdigest()[:16]
    body_path = bodies_dir / f"ir_{digest}.txt"
    body_path.write_text(
        ("n" * (_PDF_DEPTH_LEAD_CHARS - 5)) + "Pension fundin",
        encoding="utf-8",
    )
    (filings_dir / "filings_index.json").write_text(
        json.dumps(
            {
                "filings": [
                    {
                        "id": f"ir_{digest}",
                        "source": "ir_allowlist",
                        "headline": "ITV FY2025 results presentation",
                        "url": fy_url,
                        "period": "annual",
                        "has_body": True,
                        "body_path": str(body_path),
                        "priority": 130,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    full_body = (
        "ITV plc Full Year Results 2025 presentation Studios segment revenue bridge. "
        "Profit to Cash Conversion and Free Cash Flow\n"
        "Adjusted cash flow 348 451\n"
        "Net cash interest paid (excluding lease interest) (34) (18)\n"
        "Adjusted cash tax2 (62) (105)\n"
        "Pension funding (65) (3)\n"
        "Free cash flow 187 325\n" + ("y" * 300)
    )
    monkeypatch.setattr(
        "value_investor.research.filings.merge_ir_allowlist_filings",
        lambda *args, **kwargs: {"added": 0, "total_allowlist": 1, "note": "test"},
    )
    monkeypatch.setattr(
        "value_investor.research.filings.fetch_filing_body",
        lambda url: full_body if url == fy_url else None,
    )
    monkeypatch.setattr(
        "value_investor.research.filings._fetch_ir_pdf_alternate_candidates",
        lambda _url: [],
    )
    monkeypatch.setattr(
        "value_investor.research.filings.fetch_filings_investegate_company",
        lambda **kwargs: [],
    )

    result = refetch_ir_allowlist_filing_bodies(
        filings_dir,
        "ITV.L",
        company_name="ITV plc",
        max_bodies=5,
        allowlist_path=allowlist_path,
    )
    assert result["attempted"] == 1
    saved = (filings_dir / "bodies" / f"ir_{digest}.txt").read_text(encoding="utf-8")
    assert "Free cash flow 187 325" in saved
    assert not saved.rstrip().endswith("Pension fundin")


def test_eng_20260919_03_parse_ch_mgns_year_in_numbers_compact_ocr_in_memory():
    from value_investor.research.filings import parse_ch_year_in_numbers_highlights

    body = (
        "Morgan Sindall Group plc Annual Report 2025\n"
        "2025 in numbers\n"
        "Strong operating performance\n"
        "Revenue Operating profit (adjusted*)\n"
        "£5,018.6m £225./M\n"
        "(2024 £4 546 2m) (2024 £162 6m)\n"
        "Operating profit Secured worktoad\n"
        "£224.9m £11,972.2m\n"
        "(2024 £162 0m) (2024 £11,419 3m)\n"
        "Financial strength and shareholder returns\n"
    )
    parsed = parse_ch_year_in_numbers_highlights(body)
    assert parsed is not None
    assert parsed["year"] == 2025
    assert parsed["revenue_millions"] == 5018.6
    assert parsed["adjusted_operating_profit_millions"] == 225.7
    assert parsed["secured_workload_millions"] == 11972.2
    assert parsed["prior_revenue_millions"] == 4546.2
    assert parsed["secured_workload_to_revenue_ratio"] == pytest.approx(2.386, rel=1e-3)


def test_eng_20260919_03_parse_ch_mgns_year_in_numbers_multiline_in_memory():
    from value_investor.research.filings import parse_ch_year_in_numbers_highlights

    body = (
        "2024 in numbers\n"
        "Strong operating performance\n"
        "Revenue\n"
        "£4,546.2m\n"
        "(2023: £4,117.7m)\n"
        "Operating profit (adjusted*)\n"
        "£162.6m\n"
        "(2023: £141.3m)\n"
        "Operating profit\n"
        "£162.0m\n"
        "(2023: £140.6m)\n"
        "Secured workload\n"
        "£11,419.3m\n"
        "(2023: £8,920.2m)\n"
        "Materiality\n"
    )
    parsed = parse_ch_year_in_numbers_highlights(body)
    assert parsed is not None
    assert parsed["year"] == 2024
    assert parsed["adjusted_operating_profit_millions"] == 162.6
    assert parsed["prior_adjusted_operating_margin_pct"] == pytest.approx(3.43, rel=1e-2)


def test_eng_20260919_03_extract_ch_annual_year_in_numbers_mgns_l(tmp_path: Path):
    from value_investor.research.filings import extract_ch_annual_year_in_numbers

    filings_dir = tmp_path / "filings"
    bodies_dir = filings_dir / "bodies"
    bodies_dir.mkdir(parents=True)
    bodies = {
        "ch_2024": (
            "2024 in numbers\nStrong operating performance\nRevenue\n£4,546.2m\n"
            "(2023: £4,117.7m)\nOperating profit (adjusted*)\n£162.6m\n(2023: £141.3m)\n"
            "Secured workload\n£11,419.3m\n(2023: £8,920.2m)\nMateriality\n"
        ),
        "ch_2025": (
            "2025 in numbers\nStrong operating performance\n"
            "Revenue Operating profit (adjusted*)\n£5,018.6m £225.7m\n"
            "(2024 £4,546.2m) (2024 £162.6m)\nOperating profit Secured workload\n"
            "£224.9m £11,972.2m\n(2024 £162.0m) (2024 £11,419.3m)\nFinancial strength\n"
        ),
    }
    index_rows = []
    for body_id, text in bodies.items():
        path = bodies_dir / f"{body_id}.txt"
        path.write_text(text, encoding="utf-8")
        index_rows.append(
            {
                "id": body_id,
                "source": "companies_house",
                "headline": "Full accounts made up to 31 December",
                "period": "annual",
                "has_body": True,
                "body_path": str(path),
                "published_at": "2026-03-01" if body_id.endswith("2025") else "2025-03-01",
            }
        )
    (filings_dir / "filings_index.json").write_text(
        json.dumps({"filings": index_rows}),
        encoding="utf-8",
    )
    sources_dir = tmp_path / "sources"
    sources_dir.mkdir()
    payload = extract_ch_annual_year_in_numbers(
        filings_dir,
        "MGNS.L",
        sources_dir=sources_dir,
    )
    assert payload["year_count"] == 2
    assert payload["years"][-1]["year"] == 2025
    assert payload["latest_secured_workload_to_revenue_ratio"] == pytest.approx(2.386, rel=1e-3)
    assert (sources_dir / "ch_annual_year_in_numbers.json").exists()


def test_body_lag_rememo_gate_thin_alone_without_disk_bodies(tmp_path: Path):
    """eng-20260923-05: thin grade does not rememo until filing bodies land."""
    from value_investor.research.filings import body_lag_rememo_gate

    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    (filings_dir / "filings_index.json").write_text(
        json.dumps({"filings": [], "summary": {"with_body": 0}}),
        encoding="utf-8",
    )
    gate = body_lag_rememo_gate(grade="thin", memo_bodies=0, filings_dir=filings_dir)
    assert gate["eligible"] is False
    assert gate["reason"] is None


def test_body_lag_rememo_gate_zero_body_catchup_after_ingest(tmp_path: Path):
    """eng-20260923-05: zero-body euro_depth memo rememos once index reports bodies."""
    from value_investor.research.filings import body_lag_rememo_gate, count_filings_with_body

    filings_dir = tmp_path / "filings"
    bodies_dir = filings_dir / "bodies"
    bodies_dir.mkdir(parents=True)
    row_id = "ir_bn_pa_annual"
    body_path = bodies_dir / f"{row_id}.txt"
    body_path.write_text(
        "Danone consolidated financial statements revenue operating profit cash flow " * 40,
        encoding="utf-8",
    )
    (filings_dir / "filings_index.json").write_text(
        json.dumps(
            {
                "filings": [
                    {
                        "id": row_id,
                        "source": "ir_allowlist",
                        "period": "annual",
                        "has_body": True,
                        "body_path": str(body_path),
                    }
                ],
                "summary": {"with_body": 1},
            }
        ),
        encoding="utf-8",
    )
    assert count_filings_with_body(filings_dir) == 1
    gate = body_lag_rememo_gate(grade="adequate", memo_bodies=0, filings_dir=filings_dir)
    assert gate["eligible"] is True
    assert gate["reason"] == "stale_adequate_grade_zero_body_catchup_1"


def test_count_filings_with_body_reconciles_stale_index_from_disk(tmp_path: Path):
    """eng-20260927-04: rememo gate sees on-disk bodies when summary.with_body is 0."""
    from value_investor.research.filings import body_lag_rememo_gate, count_filings_with_body

    filings_dir = tmp_path / "filings"
    bodies_dir = filings_dir / "bodies"
    bodies_dir.mkdir(parents=True)
    row_id = "ifx_fy25"
    (bodies_dir / f"{row_id}.txt").write_text(
        "Infineon Technologies AG consolidated revenue operating result cash flow " * 30,
        encoding="utf-8",
    )
    (filings_dir / "filings_index.json").write_text(
        json.dumps(
            {
                "filings": [
                    {
                        "id": row_id,
                        "source": "ir_allowlist",
                        "period": "annual",
                        "has_body": False,
                    }
                ],
                "summary": {"with_body": 0},
            }
        ),
        encoding="utf-8",
    )
    assert count_filings_with_body(filings_dir) == 0
    assert (
        count_filings_with_body(
            filings_dir,
            company_name="Infineon Technologies AG",
            ticker="IFX.DE",
        )
        == 1
    )
    gate = body_lag_rememo_gate(
        grade="adequate",
        memo_bodies=0,
        filings_dir=filings_dir,
        company_name="Infineon Technologies AG",
        ticker="IFX.DE",
    )
    assert gate["eligible"] is True
    assert gate["reason"] == "stale_adequate_grade_zero_body_catchup_1"


def test_refetch_residual_reconciles_orphan_bodies_before_count(tmp_path: Path):
    """eng-20260923-05: residual refetch counts on-disk bodies for ingest-improved signal."""
    from value_investor.research.filings import refetch_residual_filing_bodies

    filings_dir = tmp_path / "filings"
    bodies_dir = filings_dir / "bodies"
    bodies_dir.mkdir(parents=True)
    row_id = "ifx_fy25"
    body_path = bodies_dir / f"{row_id}.txt"
    body_path.write_text(
        "Infineon Technologies AG consolidated statement of financial position "
        "revenue operating segment result cash flow " * 30,
        encoding="utf-8",
    )
    (filings_dir / "filings_index.json").write_text(
        json.dumps(
            {
                "filings": [
                    {
                        "id": row_id,
                        "source": "ir_allowlist",
                        "url": "https://www.infineon.com/assets/row/public/documents/corporate/investors/annual-reports/2025/2025-annual-report-v01-00-en.pdf",
                        "period": "annual",
                        "has_body": False,
                    }
                ],
                "summary": {"with_body": 0},
            }
        ),
        encoding="utf-8",
    )
    result = refetch_residual_filing_bodies(
        filings_dir,
        ticker="IFX.DE",
        company_name="Infineon Technologies AG",
        max_bodies=5,
    )
    assert result["with_body_after"] >= 1
    assert result["with_body_before"] >= 1
    payload = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    assert int(payload["summary"]["with_body"]) >= 1


@patch("value_investor.research.filings.fetch_filing_body")
def test_refetch_euro_filings_primary_bodies_merges_allowlist(mock_fetch, tmp_path: Path):
    """eng-20260923-05: euro primary pipeline merges IR allowlist and persists bodies."""
    from value_investor.research.filings import refetch_euro_filings_primary_bodies

    mock_fetch.return_value = (
        "Danone universal registration document revenue operating margin "
        "free cash flow consolidated statements " * 35
    )
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    (filings_dir / "filings_index.json").write_text(
        json.dumps({"filings": [], "summary": {"with_body": 0, "total": 0}}),
        encoding="utf-8",
    )
    result = refetch_euro_filings_primary_bodies(
        filings_dir,
        ticker="BN.PA",
        company_name="Danone S.A.",
        max_bodies=5,
    )
    assert result["with_body_after"] >= 1
    assert result["fetched"] >= 1
    assert result["ir_allowlist"].get("allowlist_count", 0) >= 1
    payload = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    assert any(row.get("has_body") for row in payload.get("filings") or [])


def test_fetch_filings_ir_allowlist_bn_pa_eng_20261118_01(tmp_path: Path):
    """eng-20261118-01: BN.PA thin_memo — IR allowlist must include FY URD + H1 2025 interim."""
    allowlist_path = tmp_path / "ir.json"
    allowlist_path.write_text(json.dumps({"urls": {}}), encoding="utf-8")

    rows = fetch_filings_ir_allowlist("BN.PA", path=allowlist_path)
    assert len(rows) >= 2
    assert all(row["source"] == "ir_allowlist" for row in rows)
    assert any(row["period"] == "annual" for row in rows)
    assert any(row["period"] == "interim" for row in rows)
    assert any("danoneurdaccessible.pdf" in row["url"] for row in rows)
    assert any("danoneinterimfinancialreport2025.pdf" in row["url"] for row in rows)
    assert "BN.PA" in _BUILTIN_IR_URLS


def test_fetch_filings_ir_allowlist_bn_pa_h1_live_eng_20261118_01():
    """eng-20261118-01: BN.PA H1 2025 statutory interim PDF passes IR allowlist validation."""
    rows = fetch_filings_ir_allowlist("BN.PA")
    interim = next(
        row
        for row in rows
        if row["period"] == "interim" and "interimfinancialreport2025" in row["url"]
    )
    body = fetch_filing_body(interim["url"])
    assert body and len(body) > 5000
    assert "danone" in body.lower()
    valid, reason = _validate_ir_allowlist_body_content(interim, body, ticker="BN.PA")
    assert valid, reason


@patch("value_investor.research.filings.fetch_filing_body")
def test_refetch_euro_filings_primary_bodies_bn_pa_thin_memo_eng_20261118_01(
    mock_fetch, tmp_path: Path
):
    """eng-20261118-01: euro primary merges new interim allowlist row on thin two-body index."""
    from value_investor.research.filings import refetch_euro_filings_primary_bodies

    mock_fetch.return_value = (
        "Danone interim financial report consolidated sales recurring operating margin "
        "free cash flow half year " * 35
    )
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    (filings_dir / "filings_index.json").write_text(
        json.dumps(
            {
                "filings": [
                    {
                        "id": "e09b7f4dd6257be5",
                        "source": "esef_direct",
                        "period": "annual",
                        "has_body": True,
                    },
                    {
                        "id": "ir_urd",
                        "source": "ir_allowlist",
                        "url": "https://www.danone.com/content/dam/corp/global/danonecom/investors/en-all-publications/2026/registrationdocuments/danoneurdaccessible.pdf",
                        "period": "annual",
                        "has_body": True,
                    },
                ],
                "summary": {"with_body": 2, "total": 2},
            }
        ),
        encoding="utf-8",
    )
    result = refetch_euro_filings_primary_bodies(
        filings_dir,
        ticker="BN.PA",
        company_name="Danone S.A.",
        max_bodies=5,
    )
    assert result["ir_allowlist"].get("attempted", 0) >= 1
    assert result["fetched"] >= 1
    assert result["with_body_after"] >= 3
    payload = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    assert int(payload["summary"]["total"]) >= 3
    assert any(row.get("period") == "interim" and row.get("has_body") for row in payload["filings"])


def test_eng_20260927_03_fetch_filings_ir_allowlist_fgp_includes_fy2026_annual_report():
    """FGP IR allowlist seeds FY2026 statutory annual report for APM glossary fetch."""
    urls = _BUILTIN_IR_URLS["FGP.L"]
    assert any("260701-firstgroup-plc-annual-report-and-accounts-2026.pdf" in url for url in urls)
    rows = fetch_filings_ir_allowlist("FGP.L", path=Path("/dev/null/empty_ir.json"))
    annual = next(
        row for row in rows if "annual-report-and-accounts-2026.pdf" in str(row.get("url") or "")
    )
    assert annual["period"] == "annual"


def test_eng_20260927_03_parse_ir_management_fcf_definitions_multiline_fgp_in_memory():
    from value_investor.research.filings import parse_ir_management_fcf_definitions

    body = (
        "• 'Adjusted operating profit' is operating profit before net\n"
        "adjusting items\n"
        "• 'Free cash flow' is the movement in adjusted net debt excluding\n"
        "proceeds from business disposals and cash outflows from dividends, "
        "share buybacks and business acquisitions.\n"
    )
    by_metric = {
        row["metric"]: row["definition"] for row in parse_ir_management_fcf_definitions(body)
    }
    assert "adjusting items" in by_metric["adjusted_operating_profit"]
    assert "share buybacks" in by_metric["free_cash_flow"]


def test_eng_20260927_03_parse_ir_apm_glossary_definitions_in_memory():
    from value_investor.research.filings import parse_ir_apm_glossary_definitions

    body = (
        "Note 4 – Alternative performance measures\n"
        "• 'Adjusted EPS' – adjusted earnings divided by the weighted average "
        "number of shares in the period.\n"
        "• 'Free cash flow' – the movement in adjusted net debt excluding dividends.\n"
    )
    by_metric = {row["metric"]: row for row in parse_ir_apm_glossary_definitions(body)}
    assert by_metric["free_cash_flow"]["definition_source"] == "apm_glossary"
    assert "weighted average" in by_metric["adjusted_eps"]["definition"]


def test_eng_20260927_03_refetch_ir_presentation_sources_pipeline(tmp_path: Path, monkeypatch):
    """Standard IR pipeline refetches allowlist bodies then writes ir_presentation_metrics.json."""

    fy2026_url = (
        "https://www.firstgroupplc.com/~/media/Files/F/Firstgroup-Plc/"
        "reports-and-presentations/presentation/"
        "260618-firstgroup-plc-fy-2026-results-presentation.pdf"
    )
    sample_body = (
        "FirstGroup plc FY 2026 Full Year Results 18 June 2026\n"
        "Statutory Ring fenced cash movements IFRS 16 Other movements Adjusted\n"
        "Cash flow from operations 756.2 8.0 (459.5) (38.5) 266.2\n"
        "Free cash flow 391.6 46.6 (364.4) - 73.8\n"
        "• 'Free cash flow' is the movement in adjusted net debt excluding dividends.\n"
        + ("detail " * 400)
    )
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    sources_dir = tmp_path / "sources"
    sources_dir.mkdir()
    (filings_dir / "filings_index.json").write_text(
        json.dumps({"filings": [], "summary": {}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "value_investor.research.filings.fetch_filing_body",
        lambda url: sample_body if url == fy2026_url else None,
    )
    result = refetch_ir_presentation_sources(
        filings_dir,
        ticker="FGP.L",
        company_name="FirstGroup plc",
        sources_dir=sources_dir,
        max_bodies=3,
    )
    assert result["note"] == "refetch_ir_presentation_sources"
    assert result["mandatory"] is True
    assert result["fetched"] >= 1
    summary = result["ir_presentation_metrics"]
    assert summary["mandatory"] is True
    assert summary["bridge_count"] >= 1
    assert summary["management_fcf_definition_count"] >= 1
    saved = json.loads((sources_dir / "ir_presentation_metrics.json").read_text(encoding="utf-8"))
    assert saved["bridge_count"] == summary["bridge_count"]


def test_eng_20261108_03_body_lag_gate_index_body_gap_despite_zero_lag(tmp_path: Path):
    """eng-20261108-03: adequate memo at body parity still rememos when index has body gaps."""
    from value_investor.research.filings import body_lag_rememo_gate

    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    rows = []
    for i in range(40):
        rows.append(
            {
                "id": f"row_{i}",
                "source": "ir_allowlist",
                "period": "annual" if i < 4 else "other",
                "has_body": i < 8,
                "url": f"https://example.com/doc{i}.pdf",
            }
        )
    (filings_dir / "filings_index.json").write_text(
        json.dumps({"filings": rows, "summary": {"total": 40, "with_body": 8}}),
        encoding="utf-8",
    )
    gate = body_lag_rememo_gate(
        grade="adequate",
        memo_bodies=8,
        memo_filings_total=8,
        filings_dir=filings_dir,
        body_lag_threshold=10,
    )
    assert gate["eligible"] is True
    assert gate["reason"] == "stale_adequate_grade_index_body_gap_8_of_40"
    assert gate["indexed_without_body"] == 32


def test_eng_20261108_03_body_lag_gate_memo_penetration_lt_total(tmp_path: Path):
    """eng-20261108-03: memo snapshot 5/20 bodies is rememo-eligible without disk lag."""
    from value_investor.research.filings import body_lag_rememo_gate

    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    (filings_dir / "filings_index.json").write_text(
        json.dumps({"filings": [], "summary": {"total": 0, "with_body": 0}}),
        encoding="utf-8",
    )
    gate = body_lag_rememo_gate(
        grade="thin",
        memo_bodies=5,
        memo_filings_total=20,
        filings_dir=filings_dir,
    )
    assert gate["eligible"] is True
    assert gate["reason"] == "stale_thin_grade_memo_penetration_5_of_20"


def test_eng_20261108_03_body_lag_gate_low_source_quality(tmp_path: Path):
    """eng-20261108-03: sub-adequate source_quality_score marks weak memo stale."""
    from value_investor.research.filings import rememo_eligibility_from_research_meta

    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    (filings_dir / "filings_index.json").write_text(
        json.dumps(
            {
                "filings": [{"id": "a1", "has_body": True, "url": "https://example.com/a.pdf"}],
                "summary": {"total": 1, "with_body": 1},
            }
        ),
        encoding="utf-8",
    )
    meta = {
        "research_verdict": "accumulate",
        "memo_quality": {
            "grade": "adequate",
            "filings_with_body": 1,
            "filings_total": 1,
            "source_quality_score": 0.48,
        },
        "source_counts": {"filings_with_body": 1, "filings_total": 1},
    }
    gate = rememo_eligibility_from_research_meta(meta, filings_dir)
    assert gate["eligible"] is True
    assert gate["reason"] == "stale_adequate_grade_source_quality_0.480"


def test_eng_20261108_03_refetch_residual_reports_index_coverage(tmp_path: Path, monkeypatch):
    """eng-20261108-03: residual refetch exposes index penetration for ingest-improved."""
    from value_investor.research.filings import refetch_residual_filing_bodies

    monkeypatch.setattr(
        "value_investor.research.filings.fetch_filing_body",
        lambda url: "Revenue operating profit cash flow statutory accounts " * 35 if url else None,
    )
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    (filings_dir / "filings_index.json").write_text(
        json.dumps(
            {
                "filings": [
                    {
                        "id": "gap_row",
                        "source": "ir_allowlist",
                        "period": "annual",
                        "has_body": False,
                        "url": "https://example.com/fy2025-annual-report.pdf",
                    }
                ],
                "summary": {"total": 3, "with_body": 0},
            }
        ),
        encoding="utf-8",
    )
    result = refetch_residual_filing_bodies(
        filings_dir,
        ticker="TEST.L",
        company_name="Test plc",
        max_bodies=2,
    )
    assert result["filings_total_before"] == 3
    assert result["indexed_without_body_before"] == 3
    assert result["with_body_after"] >= 1
    assert result["indexed_without_body_after"] < result["indexed_without_body_before"]


def test_eng_20261110_08_prioritize_buy_tier_body_lag_sweep_targets():
    """eng-20261110-08: post-run IWB rows pin BGEO.L ahead of wider buy-tier backlog."""
    from value_investor.research.filings import prioritize_buy_tier_body_lag_sweep_targets

    filing_coverage = [
        {"ticker": "ZZZ.L", "indexed_without_body": 30},
        {"ticker": "BGEO.L", "indexed_without_body": 23},
        {"ticker": "IAG.L", "indexed_without_body": 17},
        {"ticker": "HOLD.L", "indexed_without_body": 5},
    ]
    ordered = prioritize_buy_tier_body_lag_sweep_targets(filing_coverage)
    assert [row["ticker"] for row in ordered[:3]] == ["BGEO.L", "IAG.L", "ZZZ.L"]
    assert ordered[-1]["ticker"] == "HOLD.L"


def test_eng_20261110_08_run_buy_tier_body_lag_sweep_zero_success_alert(
    tmp_path: Path, monkeypatch
):
    """eng-20261110-08: sweep surfaces zero_success_alert when no bodies land."""
    from value_investor.research.filings import run_buy_tier_body_lag_sweep

    filings_dir = tmp_path / "research" / "BGEO.L" / "sources" / "filings"
    filings_dir.mkdir(parents=True)
    (filings_dir / "filings_index.json").write_text(
        json.dumps({"filings": [{"id": "g1", "has_body": False, "url": "https://example.com/a"}]}),
        encoding="utf-8",
    )

    def _noop_refetch(*_args, **_kwargs):
        return {"fetched": 0, "with_body_before": 0, "with_body_after": 0}

    monkeypatch.setattr(
        "value_investor.research.filings.refetch_uk_primary_filing_bodies",
        _noop_refetch,
    )
    monkeypatch.setattr(
        "value_investor.research.filings.sanitize_filings_index",
        lambda *_a, **_k: {"with_body_after": 0},
    )

    result = run_buy_tier_body_lag_sweep(
        filing_coverage=[
            {"ticker": "BGEO.L", "indexed_without_body": 4, "name": "Lion Finance Group PLC"},
        ],
        output_dir=tmp_path,
        company_names={"BGEO.L": "Lion Finance Group PLC"},
    )
    assert result["tickers_attempted"] == 1
    assert result["total_fetched"] == 0
    assert result["zero_success_alert"] is True
    assert result["targets"][0]["priority"] is True
    assert result["targets"][0]["indexed_without_body_before"] == 4


def test_eng_20261110_08_run_buy_tier_body_lag_sweep_reports_success_metrics(
    tmp_path: Path, monkeypatch
):
    """eng-20261110-08: sweep records per-ticker fetched and IWB delta."""
    from value_investor.research.filings import run_buy_tier_body_lag_sweep

    filings_dir = tmp_path / "research" / "BGEO.L" / "sources" / "filings"
    filings_dir.mkdir(parents=True)
    (filings_dir / "filings_index.json").write_text(
        json.dumps(
            {
                "filings": [
                    {"id": "g1", "has_body": False, "url": "https://example.com/a"},
                    {"id": "g2", "has_body": False, "url": "https://example.com/b"},
                ],
                "summary": {"total": 2, "with_body": 0},
            }
        ),
        encoding="utf-8",
    )

    def _win_refetch(*_args, **_kwargs):
        return {"fetched": 2, "with_body_before": 0, "with_body_after": 2}

    monkeypatch.setattr(
        "value_investor.research.filings.refetch_uk_primary_filing_bodies",
        _win_refetch,
    )

    def _sanitize(filings_dir, *, company_name, ticker):
        payload = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
        for row in payload.get("filings") or []:
            row["has_body"] = True
        (filings_dir / "filings_index.json").write_text(json.dumps(payload), encoding="utf-8")
        return {"with_body_after": 2}

    monkeypatch.setattr(
        "value_investor.research.filings.sanitize_filings_index",
        _sanitize,
    )

    result = run_buy_tier_body_lag_sweep(
        filing_coverage=[{"ticker": "BGEO.L", "indexed_without_body": 2}],
        output_dir=tmp_path,
        company_names={"BGEO.L": "Lion Finance Group PLC"},
    )
    assert result["total_fetched"] == 2
    assert result["zero_success_alert"] is False
    assert result["indexed_without_body_after"] < result["indexed_without_body_before"]


def test_builtin_ir_allowlist_includes_bgeo_l_eng_20261110_08():
    """eng-20261110-08: BGEO.L buy-tier body-lag sweep seeds Lion Finance Group statutory PDFs."""
    from value_investor.research.filings import _BUILTIN_IR_URLS, fetch_filings_ir_allowlist

    urls = _BUILTIN_IR_URLS.get("BGEO.L") or []
    assert any("Lion-Finance-Group-AR-25.pdf" in url for url in urls)
    assert all("bog.ge" in url or "lionfinancegroup" in url for url in urls)
    rows = fetch_filings_ir_allowlist("BGEO.L")
    assert len(rows) >= 2
    assert all(row.get("source") == "ir_allowlist" for row in rows)
    assert "annual" in {row.get("period") for row in rows}


def test_eng_20261110_08_bgeo_l_refetch_resolves_investegate_lse_pdf(tmp_path, monkeypatch):
    """eng-20261110-08: BGEO.L indexed RNS row persists body when LSE rns-pdf resolves at refetch."""
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    html_url = (
        "https://www.investegate.co.uk/announcement/rns/lion-finance-group-plc--bgeo/"
        "transaction-in-own-shares/9720001"
    )
    lse_pdf = "http://www.rns-pdf.londonstockexchange.com/rns/6879T_1-2026-9-7.pdf"
    index = {
        "ticker": "BGEO.L",
        "company_name": "Lion Finance Group PLC",
        "filings": [
            {
                "id": "bgeo_own",
                "source": "investegate_direct",
                "headline": "Transaction in Own Shares",
                "published_at": "2026-09-07T00:00:00+00:00",
                "url": html_url,
                "period": "other",
                "has_body": False,
                "body_path": None,
                "priority": 50,
            }
        ],
    }
    (filings_dir / "filings_index.json").write_text(json.dumps(index), encoding="utf-8")
    monkeypatch.setattr(
        "value_investor.research.filings.enrich_filing_rows",
        lambda rows, *, ticker, company_name: list(rows),
    )
    monkeypatch.setattr(
        "value_investor.research.filings.resolve_investegate_lse_pdf_url",
        lambda url: lse_pdf if "investegate" in str(url) else url,
    )
    body_text = "Lion Finance Group PLC transaction in own shares programme update.\n" + (
        "shares purchased " * 40
    )
    monkeypatch.setattr(
        "value_investor.research.filings.fetch_filing_body",
        lambda url, **kwargs: body_text if url == lse_pdf else None,
    )
    result = refetch_investegate_filing_bodies(
        filings_dir,
        ticker="BGEO.L",
        company_name="Lion Finance Group PLC",
        max_bodies=5,
    )
    assert result["attempted"] == 1
    assert result["fetched"] == 1
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    assert saved["filings"][0]["has_body"] is True
    assert lse_pdf in str(saved["filings"][0].get("url") or "")


def test_eng_20261129_05_body_lag_ingest_body_refresh_below_threshold(tmp_path: Path):
    """eng-20261129-05: weak memo rememos when ingest adds bodies below body_lag threshold."""
    from value_investor.research.filings import body_lag_rememo_gate

    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    rows = []
    for i in range(10):
        rows.append(
            {
                "id": f"row_{i}",
                "source": "ir_allowlist",
                "period": "annual",
                "has_body": True,
                "url": f"https://example.com/doc{i}.pdf",
            }
        )
    (filings_dir / "filings_index.json").write_text(
        json.dumps({"filings": rows, "summary": {"total": 10, "with_body": 10}}),
        encoding="utf-8",
    )
    gate = body_lag_rememo_gate(
        grade="adequate",
        memo_bodies=8,
        memo_filings_total=8,
        filings_dir=filings_dir,
        body_lag_threshold=10,
    )
    assert gate["eligible"] is True
    assert gate["reason"] == "stale_adequate_grade_ingest_body_refresh_10_was_8"
    assert gate["indexed_without_body"] == 0


def test_eng_20261129_05_library_rememo_reconciles_fresh_memo_index_gap(tmp_path: Path):
    """eng-20261129-05: Sunday rememo list uses index penetration, not summary-only body lag."""
    import value_investor.research.filings  # noqa: F401 — install_library_rememo_reconciliation
    from value_investor.research import market_store
    from value_investor.research.document import ResearchDocument
    from value_investor.storage import write_json

    root = tmp_path / "library"
    research = root / "markets" / "euro_depth" / "screen" / "research"
    ticker_dir = research / "GAP.DE"
    (ticker_dir / "sources" / "filings").mkdir(parents=True)
    write_json(
        ticker_dir / "research.json",
        ResearchDocument(
            ticker="GAP.DE",
            name="Gap Corp",
            signal="buy",
            version=1,
            created_at="2026-07-01T00:00:00+00:00",
            updated_at="2026-07-01T00:00:00+00:00",
            mode="initial",
            research_verdict="accumulate",
            research_confidence=0.7,
            memo_quality={
                "grade": "adequate",
                "filings_with_body": 8,
                "filings_total": 8,
            },
            source_counts={"filings_with_body": 8, "filings_total": 8},
        ).to_dict(),
        compact=True,
    )
    rows = [{"id": f"r{i}", "has_body": i < 8, "period": "other"} for i in range(30)]
    write_json(
        ticker_dir / "sources" / "filings" / "filings_index.json",
        {"filings": rows, "summary": {"total": 30, "with_body": 8}},
        compact=True,
    )

    eligible = market_store.library_rememo_eligible_tickers(
        root,
        tickers=["GAP.DE"],
        market_id="euro_depth",
        body_lag_threshold=10,
    )
    assert eligible["GAP.DE"] == "stale_adequate_grade_index_body_gap_8_of_30"


def test_eng_20261206_01_google_news_investegate_not_index_noise():
    """eng-20261206-01: UK RNS Google News wrappers stay fetchable until decoded."""
    from value_investor.research.filings import _is_index_noise_row, filing_lacks_material_body

    row = {
        "has_body": False,
        "source": "google_news_investegate",
        "headline": "International Consolidated Airlines Group SA Full Year Results - Investegate",
        "url": "https://news.google.com/rss/articles/CBMiIAGabc?oc=5",
        "period": "annual",
    }
    assert _is_index_noise_row(row) is False
    assert filing_lacks_material_body(row) is True

    euro_noise = {
        **row,
        "source": "google_news_euro",
        "headline": "CAIRN HOMES PLC - Euronext Markets",
    }
    assert _is_index_noise_row(euro_noise) is True


def test_eng_20261206_01_classify_preliminary_results_headline():
    """eng-20261206-01: Preliminary Results headlines classify as annual before index."""
    assert classify_rns_headline("Preliminary Results") == "annual"
    assert classify_rns_headline("Origin Enterprises plc Preliminary Results FY26") == "annual"


def test_eng_20261206_01_sanitize_rewrites_google_news_wrapper(tmp_path, monkeypatch):
    """eng-20261206-01: sanitize persists direct Investegate/LSE URL after Google News decode."""
    from value_investor.research.filings import sanitize_filings_index

    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    gnews = "https://news.google.com/rss/articles/CBMiIAGabc?oc=5"
    direct = (
        "https://www.investegate.co.uk/announcement/rns/"
        "international-consolidated-airlines--iag/full-year-results/12345"
    )
    index = {
        "ticker": "IAG.L",
        "filings": [
            {
                "id": "iag_fy",
                "source": "google_news_investegate",
                "headline": (
                    "International Consolidated Airlines Group SA Full Year Results - Investegate"
                ),
                "url": gnews,
                "period": "other",
                "has_body": False,
            }
        ],
        "summary": {"total": 1, "with_body": 0},
    }
    (filings_dir / "filings_index.json").write_text(json.dumps(index), encoding="utf-8")
    monkeypatch.setattr(
        "value_investor.research.filings.resolve_google_news_publisher_url",
        lambda url: direct if "news.google.com" in url else url,
    )
    sanitize_filings_index(
        filings_dir,
        company_name="International Consolidated Airlines Group SA",
        ticker="IAG.L",
        regime="uk_rns",
    )
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    row = saved["filings"][0]
    assert row["url"] == direct
    assert row["source"] == "investegate_resolved"
    assert row["period"] == "annual"


def test_eng_20261206_01_write_bodies_fetches_rns_google_news_wrapper(tmp_path, monkeypatch):
    """eng-20261206-01: initial ingest unified fetch decodes Google News and persists FY body."""
    from value_investor.research.filings import _write_bodies

    bodies_dir = tmp_path / "bodies"
    gnews = "https://news.google.com/rss/articles/CBMiIAGabc?oc=5"
    lse_pdf = "http://www.rns-pdf.londonstockexchange.com/rns/6879T_1-2026-9-7.pdf"
    filings = [
        {
            "id": "iag_fy_gnews",
            "source": "google_news_investegate",
            "headline": "Full Year Results 2025",
            "published_at": "2026-03-01T00:00:00+00:00",
            "url": gnews,
            "period": "annual",
            "has_body": False,
            "priority": 200,
        }
    ]
    pdf_body = (
        "International Consolidated Airlines Group SA full year results revenue operating profit. "
        + ("x" * 220)
    )
    monkeypatch.setattr(
        "value_investor.research.filings.resolve_google_news_publisher_url",
        lambda url: lse_pdf if "news.google.com" in url else url,
    )
    monkeypatch.setattr(
        "value_investor.research.filings.fetch_filing_body",
        lambda url, **kwargs: pdf_body if url == lse_pdf else None,
    )
    updated = _write_bodies(
        filings,
        bodies_dir,
        max_bodies=5,
        ticker="IAG.L",
        company_name="International Consolidated Airlines Group SA",
    )
    assert updated[0]["has_body"] is True
    assert updated[0]["url"] == lse_pdf
    assert (bodies_dir / "iag_fy_gnews.txt").exists()


def test_eng_20261213_01_resolve_investegate_document_url_finds_rns_attachment_pdf():
    """eng-20261213-01: Investegate pages may embed main-market rns-attachment PDF hrefs."""
    attachment = "https://www.londonstockexchange.com/rns-attachment/pdf/abc/itv-fy2025.pdf"
    html = f'<p>View PDF <a href="{attachment}">document</a></p>'
    assert resolve_investegate_document_url(html) == attachment


def test_eng_20261213_01_is_lse_rns_pdf_url_recognizes_rns_attachment():
    """eng-20261213-01: unified RNS fetch must treat rns-attachment paths as LSE PDFs."""
    attachment = "https://www.londonstockexchange.com/rns-attachment/pdf/abc/itv-fy2025.pdf"
    news_article = (
        "https://www.londonstockexchange.com/news-article/TSCO/interim-results-2026-27/17825401"
    )
    assert _is_lse_rns_url(attachment) is True
    assert _is_lse_rns_pdf_url(attachment) is True
    assert _is_lse_rns_url(news_article) is True
    assert _is_lse_rns_pdf_url(news_article) is False


def test_eng_20261213_01_resolve_investegate_news_article_to_rns_pdf(monkeypatch):
    """eng-20261213-01: Investegate treasury shells link to LSE news-article wrappers."""
    article = (
        "https://www.londonstockexchange.com/news-article/TSCO/interim-results-2026-27/17825401"
    )
    lse_pdf = "http://www.rns-pdf.londonstockexchange.com/rns/5705V_1-2026-9-21.pdf"
    investegate_html = f"""
    <p>BETA Close X Tesco PLC interim results.</p>
    <p>Disclaimer* copy available at: {article}</p>
    """
    article_html = f'<a href="{lse_pdf}">PDF</a>'

    def fake_get(url, headers=None, timeout=60):
        if url == article:
            return article_html.encode("utf-8")
        raise AssertionError(url)

    monkeypatch.setattr("value_investor.research.filings._http_get", fake_get)
    assert _resolve_lse_news_article_embedded_pdf(investegate_html) == lse_pdf


def test_eng_20261213_01_fetch_rns_filing_body_rns_attachment_pdf(monkeypatch):
    """eng-20261213-01: body fetch upgrades Investegate HTML to rns-attachment PDF extract."""
    investegate_url = "https://www.investegate.co.uk/announcement/rns/itv--itv/fy/1"
    attachment = "https://www.londonstockexchange.com/rns-attachment/pdf/abc/itv-fy2025.pdf"
    pdf_text = "ITV plc full year results revenue operating profit " + ("x" * 220)
    monkeypatch.setattr(
        "value_investor.research.filings.standardise_investegate_lse_fetch_url",
        lambda url: attachment if "investegate" in str(url) else url,
    )
    monkeypatch.setattr(
        "value_investor.research.filings.fetch_filing_body",
        lambda url, **kwargs: pdf_text if url == attachment else None,
    )
    body, headline = fetch_rns_filing_body(investegate_url)
    assert body == pdf_text
    assert headline is None


def test_eng_20261213_03_resolve_ir_allowlist_canonical_photo_me_host():
    """eng-20261213-03: photo-me.co.uk IR PDFs canonicalize to me-group.com (TLS mismatch)."""
    from value_investor.research.filings import _resolve_ir_allowlist_canonical

    legacy = (
        "https://photo-me.co.uk/wp-content/uploads/2026/07/"
        "260713-ME-Group-2026-Interim-Results-Presentation.pdf"
    )
    live = (
        "https://me-group.com/wp-content/uploads/2026/07/"
        "260713-ME-Group-2026-Interim-Results-Presentation.pdf"
    )
    assert _resolve_ir_allowlist_canonical(legacy, "MEGP.L") == live
    www_legacy = legacy.replace("://photo-me", "://www.photo-me")
    assert _resolve_ir_allowlist_canonical(www_legacy, "MEGP.L") == live


def test_eng_20261213_03_load_ir_allowlist_merges_hik_megp_presentation_decks():
    """eng-20261213-03: builtin allowlist ships HIK/MEGP results-presentation PDFs for ingest IR."""
    from value_investor.research.filings import fetch_filings_ir_allowlist

    hik_fy = (
        "https://www.hikma.com/media/d54itxkb/"
        "hikma-pharmaceuticals-plc-2025-fy-presentation-vfinal-260226.pdf"
    )
    megp_h1 = (
        "https://me-group.com/wp-content/uploads/2026/07/"
        "260713-ME-Group-2026-Interim-Results-Presentation.pdf"
    )
    hik_urls = {row["url"] for row in fetch_filings_ir_allowlist("HIK.L")}
    megp_urls = {row["url"] for row in fetch_filings_ir_allowlist("MEGP.L")}
    assert hik_fy in hik_urls
    assert megp_h1 in megp_urls


def test_eng_20261213_03_refetch_megp_photo_me_url_fetches_via_me_group(
    tmp_path: Path, monkeypatch
):
    """eng-20261213-03: indexed photo-me.co.uk presentation rows migrate and fetch me-group.com."""
    import hashlib

    from value_investor.research.filings import refetch_ir_allowlist_filing_bodies

    legacy = (
        "https://photo-me.co.uk/wp-content/uploads/2026/07/"
        "260713-ME-Group-2026-Interim-Results-Presentation.pdf"
    )
    live = (
        "https://me-group.com/wp-content/uploads/2026/07/"
        "260713-ME-Group-2026-Interim-Results-Presentation.pdf"
    )

    def _ir_id(url: str) -> str:
        return f"ir_{hashlib.sha256(url.encode()).hexdigest()[:16]}"

    filings_dir = tmp_path / "filings"
    bodies_dir = filings_dir / "bodies"
    bodies_dir.mkdir(parents=True)
    (filings_dir / "filings_index.json").write_text(
        json.dumps(
            {
                "ticker": "MEGP.L",
                "filings": [
                    {
                        "id": _ir_id(legacy),
                        "source": "ir_allowlist",
                        "headline": "IR allowlist document — legacy photo-me presentation",
                        "url": legacy,
                        "period": "interim",
                        "has_body": False,
                        "priority": 125,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    fetched_urls: list[str] = []

    def _fake_ir_fetch(row, **kwargs):
        fetched_urls.append(str(row.get("url") or ""))
        return (
            "ME Group International plc Interim Results H1 2026\nCore Business Activity\n"
            "Photo.ME Wash.ME segment tables\n"
            "Core operating margin 12.0% 13.5% 11.0% 12.5%\n"
            "Proposed interim dividend of 3.6 pence per share\n" + ("detail " * 400),
            "pdf",
        )

    monkeypatch.setattr(
        "value_investor.research.filings.load_ir_url_allowlist",
        lambda path=None: {"MEGP.L": [legacy]},
    )
    monkeypatch.setattr(
        "value_investor.research.filings._fetch_ir_allowlist_body",
        _fake_ir_fetch,
    )
    monkeypatch.setattr(
        "value_investor.research.filings.fetch_filings_investegate_company",
        lambda **kwargs: [],
    )
    result = refetch_ir_allowlist_filing_bodies(
        filings_dir,
        "MEGP.L",
        company_name="ME Group International plc",
        max_bodies=2,
    )
    assert result["fetched"] >= 1
    saved = json.loads((filings_dir / "filings_index.json").read_text(encoding="utf-8"))
    row = next(
        f for f in saved["filings"] if f.get("source") == "ir_allowlist" and f.get("has_body")
    )
    assert row["url"] == live
    assert live in fetched_urls


def test_eng_20261213_03_refetch_ir_presentation_writes_segment_margin_metrics(
    tmp_path: Path, monkeypatch
):
    """eng-20261213-03: HIK FY deck refetch extracts segment operating margin table metrics."""
    from value_investor.research.filings import refetch_ir_presentation_sources

    fy_url = (
        "https://www.hikma.com/media/d54itxkb/"
        "hikma-pharmaceuticals-plc-2025-fy-presentation-vfinal-260226.pdf"
    )
    sample_body = (
        "Hikma Pharmaceuticals 2025 Full year results\n"
        "Three high quality businesses\n"
        "Injectables Branded Hikma Rx\n"
        "Core operating margin 18.5% 17.2% 16.0% 15.1% 14.0% 13.2%\n"
        "Cash flow, capex, and balance sheet\n"
        "Dec 2024 Dec 2025 Operating cash flow 564 436\n" + ("detail " * 400)
    )
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    sources_dir = tmp_path / "sources"
    sources_dir.mkdir()
    (filings_dir / "filings_index.json").write_text(
        json.dumps({"filings": [], "summary": {}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "value_investor.research.filings.load_ir_url_allowlist",
        lambda path=None: {"HIK.L": [fy_url]},
    )
    monkeypatch.setattr(
        "value_investor.research.filings.fetch_filing_body",
        lambda url: sample_body if url == fy_url else None,
    )
    result = refetch_ir_presentation_sources(
        filings_dir,
        ticker="HIK.L",
        company_name="Hikma Pharmaceuticals PLC",
        sources_dir=sources_dir,
        max_bodies=1,
    )
    assert result["fetched"] >= 1
    summary = result["ir_presentation_metrics"]
    assert summary["segment_split_count"] >= 1
    saved = json.loads((sources_dir / "ir_presentation_metrics.json").read_text(encoding="utf-8"))
    split_types = {row["split_type"] for row in saved["segment_revenue_splits"]}
    assert "segment_operating_margin" in split_types


def test_eng_20261209_03_overlay_rememo_adjusted_signal_vs_verdict(tmp_path: Path):
    """eng-20261209-03: strong full-body memos rememo when overlay adjusted ≠ verdict."""
    from value_investor.research.filings import rememo_eligibility_from_research_meta

    sources = tmp_path / "sources"
    filings_dir = sources / "filings"
    filings_dir.mkdir(parents=True)
    (filings_dir / "filings_index.json").write_text(
        json.dumps(
            {
                "filings": [{"id": "a1", "has_body": True}],
                "summary": {"total": 1, "with_body": 1},
            }
        ),
        encoding="utf-8",
    )
    (sources / "screening_snapshot.json").write_text(
        json.dumps(
            {
                "ticker": "MEGP.L",
                "signal": "strong_buy",
                "adjusted_signal": "buy",
                "research_verdict": "accumulate",
            }
        ),
        encoding="utf-8",
    )
    meta = {
        "signal": "strong_buy",
        "research_verdict": "accumulate",
        "updated_at": "2026-11-01T00:00:00+00:00",
        "memo_quality": {
            "grade": "strong",
            "filings_with_body": 1,
            "filings_total": 1,
        },
        "source_counts": {"filings_with_body": 1, "filings_total": 1},
    }
    gate = rememo_eligibility_from_research_meta(meta, filings_dir)
    assert gate["eligible"] is True
    assert gate["reason"] == "overlay_stale_adjusted_buy_vs_verdict_accumulate"


def test_eng_20261209_03_overlay_rememo_ignores_live_adjusted_without_snapshot(
    tmp_path: Path,
):
    """eng-20261209-03: buy + accumulate without a stored overlay stays ineligible.

    ``compute_adjusted_signal`` keeps the screen signal for accumulate, so a live
    buy-vs-accumulate comparison would admit every buy-tier accumulate memo.
    """
    from value_investor.research.filings import rememo_eligibility_from_research_meta

    sources = tmp_path / "sources"
    filings_dir = sources / "filings"
    filings_dir.mkdir(parents=True)
    (filings_dir / "filings_index.json").write_text(
        json.dumps({"filings": [], "summary": {"total": 0, "with_body": 0}}),
        encoding="utf-8",
    )
    meta = {
        "signal": "buy",
        "research_verdict": "accumulate",
        "updated_at": "2026-07-01T00:00:00+00:00",
        "memo_quality": {
            "grade": "adequate",
            "filings_with_body": 0,
            "filings_total": 0,
        },
        "source_counts": {"filings_with_body": 0, "filings_total": 0},
    }
    gate = rememo_eligibility_from_research_meta(meta, filings_dir)
    assert gate["eligible"] is False


def test_eng_20261209_03_refresh_sources_fcf_syncs_screen_snapshot_ttm(tmp_path: Path):
    """eng-20261209-03: Yahoo cashflow refresh updates FCF TTM on screening_snapshot."""
    sources = tmp_path / "research" / "MEGP.L" / "sources"
    sources.mkdir(parents=True)
    financials = {
        "ticker": "MEGP.L",
        "cash_flow": {
            "2025": {
                "Operating Cash Flow": 90_000_000.0,
                "Capital Expenditure": -65_000_000.0,
            }
        },
        "quarterly_cashflow": {
            "2025-12-31": {"Free Cash Flow": 16_963_000.0},
            "2025-09-30": {"Free Cash Flow": 16_963_000.0},
            "2025-06-30": {"Free Cash Flow": 16_963_000.0},
            "2025-03-31": {"Free Cash Flow": 16_963_000.0},
        },
        "cashflow_metrics": {},
    }
    (sources / "financials_annual.json").write_text(json.dumps(financials), encoding="utf-8")
    (sources / "screening_snapshot.json").write_text(
        json.dumps(
            {
                "ticker": "MEGP.L",
                "signal": "buy",
                "fcf": {"screen_ttm": 99_000_000.0},
                "cashflow_metrics": {},
            }
        ),
        encoding="utf-8",
    )

    result = refresh_sources_yahoo_cashflow_metrics(ticker="MEGP.L", sources_dir=sources)

    assert result["updated"] is True
    stored_fin = json.loads((sources / "financials_annual.json").read_text(encoding="utf-8"))
    assert "screen_inputs_refreshed_at" in stored_fin["cashflow_metrics"]
    snapshot = json.loads((sources / "screening_snapshot.json").read_text(encoding="utf-8"))
    assert snapshot["fcf"]["screen_ttm"] == pytest.approx(67_852_000.0)
    assert snapshot["cashflow_metrics"]["free_cashflow_ttm"] == pytest.approx(67_852_000.0)


def test_eng_20261209_03_library_rememo_overlay_stale_fcf_inputs(tmp_path: Path):
    """eng-20261209-03: Sunday rememo admits strong memo after FCF screen-input refresh."""
    import value_investor.research.filings  # noqa: F401 — install_library_rememo_reconciliation
    from value_investor.research import market_store
    from value_investor.storage import write_json

    root = tmp_path / "library"
    ticker_dir = root / "markets" / "euro_depth" / "screen" / "research" / "FCF.DE"
    sources = ticker_dir / "sources"
    filings_dir = sources / "filings"
    filings_dir.mkdir(parents=True)
    write_json(
        ticker_dir / "research.json",
        {
            "ticker": "FCF.DE",
            "signal": "buy",
            "research_verdict": "accumulate",
            "updated_at": "2026-10-01T00:00:00+00:00",
            "memo_quality": {
                "grade": "strong",
                "filings_with_body": 5,
                "filings_total": 5,
                "screen_fcf_fingerprint": {
                    "free_cashflow_ttm": 15_565_750.0,
                    "filing_aligned_fcf_canonical": 25_153_000.0,
                },
            },
            "source_counts": {"filings_with_body": 5, "filings_total": 5},
        },
        compact=True,
    )
    write_json(
        filings_dir / "filings_index.json",
        {"filings": [{"id": "a1", "has_body": True}] * 5, "summary": {"total": 5, "with_body": 5}},
        compact=True,
    )
    write_json(
        sources / "financials_annual.json",
        {
            "cashflow_metrics": {
                "free_cashflow_ttm": 16_963_000.0,
                "filing_aligned_fcf_canonical": 25_153_000.0,
                "screen_inputs_refreshed_at": "2026-12-09T12:00:00+00:00",
            }
        },
        compact=True,
    )
    write_json(
        sources / "screening_snapshot.json",
        {
            "ticker": "FCF.DE",
            "signal": "buy",
            "adjusted_signal": "accumulate",
            "research_verdict": "accumulate",
        },
        compact=True,
    )

    eligible = market_store.library_rememo_eligible_tickers(
        root,
        tickers=["FCF.DE"],
        market_id="euro_depth",
    )
    assert eligible["FCF.DE"] == "overlay_stale_screen_fcf_inputs"

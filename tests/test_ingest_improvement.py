"""Tests for ingest-only improvement executor."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from value_investor.research.filings import sanitize_filings_index
from value_investor.research.format import format_ingest_improvement_text
from value_investor.research.ingest_improvement import (
    BODY_GAP_BATCH_TICKERS,
    DEFAULT_INGEST_IMPROVEMENT_CAP,
    DEFAULT_WEEKDAY_BATCH_MAX_TARGETS,
    LOW_PENETRATION_BATCH_TICKERS,
    IngestImprovementSummary,
    IngestImprovementTarget,
    _filing_coverage,
    _has_outstanding_ingest_gap,
    _intensive_refetch_before_source_ingest,
    _is_low_penetration_pack,
    _planned_sources_for_ticker,
    _run_improvement_primary_body_refetch,
    map_suggestion_to_source_ids,
    run_ingest_improvement_pass,
    select_ingest_improvement_targets,
    ticker_deadline_budget,
)
from value_investor.research.store import ResearchStore
from value_investor.summary import CompanyReport


@pytest.fixture(autouse=True)
def _discovery_stores_in_tmp(tmp_path, monkeypatch):
    from value_investor import ingest_discovery_scan

    real = ingest_discovery_scan.run_buy_tier_discovery_scan

    def scan(*args, **kwargs):
        kwargs.setdefault("summary_path", tmp_path / "ingest_discovery_scan_summary.json")
        kwargs.setdefault("curiosity_path", tmp_path / "ingest_discovery_curiosity.json")
        return real(*args, **kwargs)

    monkeypatch.setattr(ingest_discovery_scan, "run_buy_tier_discovery_scan", scan)


def test_sunday_ingest_cap_matches_weekday_learning_phase():
    assert DEFAULT_INGEST_IMPROVEMENT_CAP == DEFAULT_WEEKDAY_BATCH_MAX_TARGETS == 62


def _report(ticker: str, name: str, signal: str = "strong_buy") -> CompanyReport:
    return CompanyReport(
        ticker=ticker,
        name=name,
        sector="Industrials",
        signal=signal,
        models_passed=5,
        model_count=10,
        composite_score=0.7,
        sector_composite_score=0.8,
        families_passed=4,
        passed_families="cheapness,quality",
        data_quality_score=0.9,
        metrics_present=18,
        metrics_total=20,
        weeks_at_signal=1,
        signal_trend="new",
        conviction_score=0.5,
        stability_label="new",
        timing_signal="neutral",
        timing_score=0.0,
        rsi_14=50.0,
        price_vs_sma200_pct=0.0,
        action_note="",
        trade_plan=None,
        summary="test",
        passed_models=[],
        key_metrics={},
    )


def test_map_suggestion_to_source_ids():
    assert "companies_house_accounts" in map_suggestion_to_source_ids(
        "Add Companies House filed-accounts PDF fetch"
    )
    assert "investegate_rns_full" in map_suggestion_to_source_ids(
        "Add Investegate/LSE RNS direct HTML fetch"
    )
    assert "company_ir_presentation" in map_suggestion_to_source_ids(
        "Fetch company IR results presentation PDF"
    )
    assert "sec_exhibits" in map_suggestion_to_source_ids(
        "dual-list SEDAR+ 20-F/AIF for annual accounts"
    )
    assert "company_ir_presentation" in map_suggestion_to_source_ids(
        "Fetch ITV investor-relations results presentation PDFs (segment revenue, Studios margin range, dividend policy, pro-forma cash flow) from allowlisted IR URLs post-results."
    )
    assert "company_ir_presentation" in map_suggestion_to_source_ids(
        "Extract consolidated cash-flow statement and related party transactions from annual report PDF"
    )


def test_map_suggestion_to_companies_house_for_statutory_notes():
    suggestion = (
        "Deep-fetch full Companies House PDF/iXBRL notes for pensions, "
        "borrowings/covenants, consolidated cash flow, and segment information"
    )
    ids = map_suggestion_to_source_ids(suggestion)
    assert "companies_house_accounts" in ids
    assert ids[0] == "companies_house_accounts"


def test_planned_sources_includes_ir_presentation_for_itv_l():
    from value_investor.research.filings import fetch_filings_ir_allowlist

    inventory = {
        "thin": ["filings_bodies"],
        "filings_summary": {"with_body": 0, "total": 5},
    }
    planned = _planned_sources_for_ticker(
        ticker="ITV.L",
        market="ftse350",
        inventory=inventory,
        ingest_suggestions=[
            {
                "suggestion": (
                    "Fetch ITV investor-relations results presentation PDFs "
                    "(segment revenue, Studios margin range, dividend policy, pro-forma cash flow)"
                )
            }
        ],
        filings_with_body=0,
    )
    planned_ids = {row["id"] for row in planned}
    assert "company_ir_presentation" in planned_ids
    assert fetch_filings_ir_allowlist("ITV.L")


def test_planned_sources_includes_ir_presentation_for_gftu_l():
    from value_investor.research.filings import fetch_filings_ir_allowlist

    inventory = {
        "thin": ["filings_bodies"],
        "filings_summary": {"with_body": 2, "total": 5},
    }
    planned = _planned_sources_for_ticker(
        ticker="GFTU.L",
        market="ftse350",
        inventory=inventory,
        ingest_suggestions=[],
        filings_with_body=2,
    )
    planned_ids = {row["id"] for row in planned}
    assert "company_ir_presentation" in planned_ids
    assert fetch_filings_ir_allowlist("GFTU.L")


def test_planned_sources_includes_ir_presentation_for_fgp_l():
    from value_investor.research.filings import fetch_filings_ir_allowlist

    inventory = {
        "thin": ["filings_bodies"],
        "filings_summary": {"with_body": 0, "total": 5},
    }
    planned = _planned_sources_for_ticker(
        ticker="FGP.L",
        market="ftse350",
        inventory=inventory,
        ingest_suggestions=[
            {
                "suggestion": (
                    "Implement company_ir_presentation fetch from FirstGroup IR allowlist "
                    "to bridge FCF and working capital tables"
                )
            }
        ],
        filings_with_body=0,
    )
    planned_ids = {row["id"] for row in planned}
    assert "company_ir_presentation" in planned_ids
    assert fetch_filings_ir_allowlist("FGP.L")


def test_planned_sources_includes_ir_presentation_for_ebo_ax():
    from value_investor.research.filings import fetch_filings_ir_allowlist

    inventory = {
        "thin": ["filings_bodies"],
        "filings_summary": {"with_body": 0, "total": 0},
    }
    planned = _planned_sources_for_ticker(
        ticker="EBO.AX",
        market="asx200",
        inventory=inventory,
        ingest_suggestions=[],
        filings_with_body=0,
    )
    planned_ids = {row["id"] for row in planned}
    assert "company_ir_presentation" in planned_ids
    assert len(fetch_filings_ir_allowlist("EBO.AX")) >= 4


def test_planned_sources_includes_ir_presentation_for_tsx60_su_to():
    """eng-20260912-21: SU.TO IWB uses SEC exhibit IR allowlist when suncor.com is bot-gated."""
    from value_investor.research.filings import fetch_filings_ir_allowlist

    inventory = {
        "thin": ["filings_bodies"],
        "filings_summary": {"with_body": 26, "total": 43},
    }
    planned = _planned_sources_for_ticker(
        ticker="SU.TO",
        market="tsx60",
        inventory=inventory,
        ingest_suggestions=[],
        filings_with_body=26,
    )
    planned_ids = {row["id"] for row in planned}
    assert "company_ir_presentation" in planned_ids
    assert len(fetch_filings_ir_allowlist("SU.TO")) == 5


def test_planned_sources_includes_ir_presentation_for_sti_c6l_si():
    """eng-20261116-01: C6L.SI zero_body — ingest improvement plans SGX IR allowlist refetch."""
    from value_investor.research.filings import fetch_filings_ir_allowlist

    inventory = {
        "thin": ["filings_bodies"],
        "filings_summary": {"with_body": 0, "total": 4},
    }
    planned = _planned_sources_for_ticker(
        ticker="C6L.SI",
        market="sti",
        inventory=inventory,
        ingest_suggestions=[],
        filings_with_body=0,
    )
    planned_ids = {row["id"] for row in planned}
    assert "company_ir_presentation" in planned_ids
    rows = fetch_filings_ir_allowlist("C6L.SI")
    assert len(rows) == 3
    assert all("links.sgx.com" in str(row.get("url") or "") for row in rows)


def test_planned_sources_includes_ir_presentation_for_euro_depth_dq7a_ir():
    """eng-20261114-01: DQ7A.IR zero_body gap — ingest improvement plans Donegal IR allowlist refetch."""
    from value_investor.research.filings import fetch_filings_ir_allowlist

    inventory = {
        "thin": ["filings_bodies"],
        "filings_summary": {"with_body": 0, "total": 2},
    }
    planned = _planned_sources_for_ticker(
        ticker="DQ7A.IR",
        market="euro_depth",
        inventory=inventory,
        ingest_suggestions=[],
        filings_with_body=0,
    )
    planned_ids = {row["id"] for row in planned}
    assert "company_ir_presentation" in planned_ids
    rows = fetch_filings_ir_allowlist("DQ7A.IR")
    assert len(rows) == 2
    assert all("donegaligroup.com" in str(row.get("url") or "") for row in rows)


def test_planned_sources_includes_ir_presentation_for_oiz_ir_eng_20261202_04():
    """eng-20261202-04: OIZ.IR unmeasured — ingest plans company_ir_presentation from builtin allowlist."""
    from value_investor.research.filings import fetch_filings_ir_allowlist

    inventory = {
        "thin": ["filings_bodies", "ir_presentation_metrics"],
        "filings_summary": {"with_body": 0, "total": 0},
    }
    planned = _planned_sources_for_ticker(
        ticker="OIZ.IR",
        market="iseq20",
        inventory=inventory,
        ingest_suggestions=[],
        filings_with_body=0,
    )
    planned_ids = {row["id"] for row in planned}
    assert "company_ir_presentation" in planned_ids
    rows = fetch_filings_ir_allowlist("OIZ.IR")
    assert len(rows) >= 4
    periods = {row["period"] for row in rows}
    assert "interim" in periods
    assert "trading_update" in periods


def test_planned_sources_includes_ir_presentation_for_asx200_unmeasured():
    from value_investor.research.filings import fetch_filings_ir_allowlist

    inventory = {
        "thin": ["filings_bodies"],
        "filings_summary": {"with_body": 0, "total": 0},
    }
    for ticker in ("CDA.AX", "BSL.AX", "PXA.AX"):
        planned = _planned_sources_for_ticker(
            ticker=ticker,
            market="asx200",
            inventory=inventory,
            ingest_suggestions=[],
            filings_with_body=0,
        )
        planned_ids = {row["id"] for row in planned}
        assert "company_ir_presentation" in planned_ids
        assert len(fetch_filings_ir_allowlist(ticker)) >= 4


def test_select_ingest_improvement_targets_prioritises_missing_annual_bodies(tmp_path: Path):
    output_dir = tmp_path / "output"
    sources = output_dir / "research" / "MEGP.L" / "sources" / "filings"
    sources.mkdir(parents=True)
    (sources / "filings_index.json").write_text(
        json.dumps(
            {
                "summary": {
                    "total": 3,
                    "annual": 1,
                    "interim": 1,
                    "trading_update": 1,
                    "with_body": 1,
                },
                "filings": [
                    {"period": "annual", "has_body": False},
                    {"period": "interim", "has_body": True},
                    {"period": "trading_update", "has_body": False},
                ],
            }
        ),
        encoding="utf-8",
    )

    targets = select_ingest_improvement_targets(
        [_report("MEGP.L", "ME Group International plc")],
        output_dir=output_dir,
        suggestions_path=tmp_path / "missing.json",
        max_targets=3,
    )

    assert len(targets) == 1
    assert targets[0].ticker == "MEGP.L"
    assert targets[0].priority_score >= 4.0


def test_inspect_local_sources_includes_period_coverage(tmp_path: Path):
    from value_investor.research.gap_fill_sources import inspect_local_sources

    sources_dir = tmp_path / "sources"
    filings_dir = sources_dir / "filings"
    filings_dir.mkdir(parents=True)
    (filings_dir / "filings_index.json").write_text(
        json.dumps(
            {
                "summary": {
                    "total": 2,
                    "annual": 1,
                    "trading_update": 1,
                    "with_body": 0,
                },
                "filings": [
                    {"period": "annual", "has_body": False},
                    {"period": "trading_update", "has_body": False},
                ],
            }
        ),
        encoding="utf-8",
    )

    inventory = inspect_local_sources(sources_dir)
    assert inventory["period_coverage"]["annual"]["total"] == 1
    assert inventory["period_coverage"]["trading_update"]["total"] == 1
    assert inventory["filings_summary"]["period_coverage"]["annual"]["with_body"] == 0


def test_filing_coverage_vty_s838_interim_does_not_false_gap(tmp_path: Path):
    """eng-20260922-02: s838 parent-only interim must not inflate interim gap scoring."""
    from value_investor.research.ingest_improvement import (
        _filing_coverage,
        _has_outstanding_ingest_gap,
    )
    from value_investor.research.store import ResearchStore

    output_dir = tmp_path / "output"
    filings_dir = output_dir / "research" / "VTY.L" / "sources" / "filings"
    filings_dir.mkdir(parents=True)
    (filings_dir / "filings_index.json").write_text(
        json.dumps(
            {
                "summary": {
                    "total": 3,
                    "annual": 1,
                    "interim": 2,
                    "trading_update": 0,
                    "other": 0,
                    "with_body": 3,
                    "period_coverage": {
                        "annual": {"total": 1, "with_body": 1},
                        "interim": {"total": 1, "with_body": 1},
                        "trading_update": {"total": 0, "with_body": 0},
                        "other": {"total": 0, "with_body": 0},
                    },
                },
                "filings": [
                    {
                        "id": "ch_group",
                        "period": "annual",
                        "entity_type": "consolidated",
                        "has_body": True,
                    },
                    {
                        "id": "ch_interim_consolidated",
                        "period": "interim",
                        "entity_type": "consolidated",
                        "has_body": True,
                    },
                    {
                        "id": "ch_interim_s838",
                        "period": "interim",
                        "entity_type": "s838_holding",
                        "has_body": True,
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    store = ResearchStore(output_dir)
    coverage = _filing_coverage(store, "VTY.L", output_dir)
    assert coverage["filings_interim"] == 1
    assert coverage["interim_with_body"] == 1
    assert not _has_outstanding_ingest_gap(coverage, ticker="VTY.L")


def test_filing_coverage_shel_duplicate_sec_url_does_not_false_gap(tmp_path: Path):
    """eng-20260922-04: sec_edgar + ir_allowlist twins must not inflate period body gaps."""
    from value_investor.research.ingest_improvement import (
        _filing_coverage,
        _has_outstanding_ingest_gap,
    )
    from value_investor.research.store import ResearchStore

    output_dir = tmp_path / "output"
    filings_dir = output_dir / "research" / "SHEL.L" / "sources" / "filings"
    bodies_dir = filings_dir / "bodies"
    bodies_dir.mkdir(parents=True)
    sec_url = "https://www.sec.gov/Archives/edgar/data/1306965/000162828026017024/shel-20251231.htm"
    body_path = bodies_dir / "sec20f.txt"
    body_path.write_text(
        "Shell plc consolidated financial statements.\n" + ("x" * 400), encoding="utf-8"
    )
    (filings_dir / "filings_index.json").write_text(
        json.dumps(
            {
                "summary": {
                    "total": 2,
                    "annual": 2,
                    "interim": 0,
                    "with_body": 1,
                    "period_coverage": {
                        "annual": {"total": 2, "with_body": 1},
                        "interim": {"total": 0, "with_body": 0},
                    },
                },
                "filings": [
                    {
                        "id": "ir_annual",
                        "source": "ir_allowlist",
                        "period": "annual",
                        "entity_type": "consolidated",
                        "url": sec_url,
                        "has_body": False,
                    },
                    {
                        "id": "sec_annual",
                        "source": "sec_edgar",
                        "period": "annual",
                        "entity_type": "consolidated",
                        "url": sec_url,
                        "has_body": True,
                        "body_path": str(body_path),
                    },
                    {
                        "id": "h1_rns",
                        "source": "investegate_direct",
                        "headline": "Half Year Results",
                        "period": "interim",
                        "entity_type": "consolidated",
                        "url": "https://www.investegate.co.uk/announcement/rns/shell--shel/half-year-results/1",
                        "has_body": True,
                        "body_path": str(body_path),
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    sanitize_filings_index(
        filings_dir,
        company_name="Shell plc",
        ticker="SHEL.L",
    )
    store = ResearchStore(output_dir)
    coverage = _filing_coverage(store, "SHEL.L", output_dir)
    assert coverage["indexed_without_body"] == 0
    assert coverage["filings_annual"] == coverage["annual_with_body"]
    assert coverage["filings_interim"] == coverage["interim_with_body"]
    assert not _has_outstanding_ingest_gap(coverage, ticker="SHEL.L")


def test_filing_coverage_shel_acquisition_rns_does_not_false_gap(tmp_path: Path):
    """eng-20261014-02: ARC Resources completion RNS must not read as an annual body gap."""
    from value_investor.research.ingest_improvement import (
        _filing_coverage,
        _has_outstanding_ingest_gap,
    )
    from value_investor.research.store import ResearchStore

    output_dir = tmp_path / "output"
    filings_dir = output_dir / "research" / "SHEL.L" / "sources" / "filings"
    bodies_dir = filings_dir / "bodies"
    bodies_dir.mkdir(parents=True)
    sec_url = "https://www.sec.gov/Archives/edgar/data/1306965/000162828026017024/shel-20251231.htm"
    body_path = bodies_dir / "sec20f.txt"
    body_path.write_text(
        "Shell plc consolidated financial statements.\n" + ("x" * 400), encoding="utf-8"
    )
    (filings_dir / "filings_index.json").write_text(
        json.dumps(
            {
                "summary": {
                    "total": 4,
                    "annual": 2,
                    "interim": 1,
                    "with_body": 2,
                    "period_coverage": {
                        "annual": {"total": 2, "with_body": 1},
                        "interim": {"total": 1, "with_body": 1},
                    },
                },
                "filings": [
                    {
                        "id": "ir_annual",
                        "source": "ir_allowlist",
                        "period": "annual",
                        "entity_type": "consolidated",
                        "url": sec_url,
                        "has_body": False,
                    },
                    {
                        "id": "sec_annual",
                        "source": "sec_edgar",
                        "period": "annual",
                        "entity_type": "consolidated",
                        "url": sec_url,
                        "has_body": True,
                        "body_path": str(body_path),
                    },
                    {
                        "id": "h1_rns",
                        "source": "investegate_direct",
                        "headline": "Half Year Results",
                        "period": "interim",
                        "entity_type": "consolidated",
                        "url": "https://www.investegate.co.uk/announcement/rns/shell--shel/half-year-results/1",
                        "has_body": True,
                        "body_path": str(body_path),
                    },
                    {
                        "id": "arc_deal",
                        "source": "investegate_direct",
                        "headline": "Shell completes acquisition of ARC Resources",
                        "period": "other",
                        "entity_type": "other",
                        "url": "https://www.investegate.co.uk/announcement/gnw/shell--shel/shell-completes-acquisition-of-arc-resources-/9752764",
                        "has_body": False,
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    sanitize_filings_index(
        filings_dir,
        company_name="Shell plc",
        ticker="SHEL.L",
    )
    store = ResearchStore(output_dir)
    coverage = _filing_coverage(store, "SHEL.L", output_dir)
    assert coverage["indexed_without_body"] == 0
    assert coverage["filings_annual"] == coverage["annual_with_body"]
    assert coverage["filings_interim"] == coverage["interim_with_body"]
    assert not _has_outstanding_ingest_gap(coverage, ticker="SHEL.L")


def test_filing_coverage_shel_ir_allowlist_sec_twins_no_gap_before_sanitize(tmp_path: Path):
    """eng-20261023-02: bodied sec_edgar twins must not leave IR allowlist IWB gaps."""
    from value_investor.research.ingest_improvement import (
        _filing_coverage,
        _has_outstanding_ingest_gap,
    )
    from value_investor.research.store import ResearchStore

    output_dir = tmp_path / "output"
    filings_dir = output_dir / "research" / "SHEL.L" / "sources" / "filings"
    bodies_dir = filings_dir / "bodies"
    bodies_dir.mkdir(parents=True)
    sec_annual = (
        "https://www.sec.gov/Archives/edgar/data/1306965/000162828026017024/shel-20251231.htm"
    )
    sec_interim = (
        "https://www.sec.gov/Archives/edgar/data/1306965/000162828026031628/shellq120266-k.htm"
    )
    annual_body = bodies_dir / "74018f3f90d5a582.txt"
    interim_body = bodies_dir / "1a2ddc2b6036d0f6.txt"
    annual_body.write_text("Shell Form 20-F consolidated.\n" + ("x" * 400), encoding="utf-8")
    interim_body.write_text("Shell Q1 2026 6-K interim.\n" + ("x" * 400), encoding="utf-8")
    (filings_dir / "filings_index.json").write_text(
        json.dumps(
            {
                "summary": {
                    "total": 4,
                    "annual": 2,
                    "interim": 2,
                    "with_body": 2,
                    "period_coverage": {
                        "annual": {"total": 2, "with_body": 1},
                        "interim": {"total": 2, "with_body": 1},
                    },
                },
                "filings": [
                    {
                        "id": "ir_annual",
                        "source": "ir_allowlist",
                        "period": "annual",
                        "entity_type": "consolidated",
                        "url": sec_annual,
                        "has_body": False,
                    },
                    {
                        "id": "ir_interim",
                        "source": "ir_allowlist",
                        "period": "interim",
                        "entity_type": "consolidated",
                        "url": sec_interim,
                        "has_body": False,
                    },
                    {
                        "id": "sec_annual",
                        "source": "sec_edgar",
                        "period": "annual",
                        "entity_type": "consolidated",
                        "url": sec_annual,
                        "has_body": True,
                        "body_path": str(annual_body),
                    },
                    {
                        "id": "sec_interim",
                        "source": "sec_edgar",
                        "period": "interim",
                        "entity_type": "consolidated",
                        "url": sec_interim,
                        "has_body": True,
                        "body_path": str(interim_body),
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    store = ResearchStore(output_dir)
    coverage = _filing_coverage(store, "SHEL.L", output_dir)
    assert coverage["indexed_without_body"] == 0
    assert coverage["filings_annual"] == coverage["annual_with_body"]
    assert coverage["filings_interim"] == coverage["interim_with_body"]
    assert not _has_outstanding_ingest_gap(coverage, ticker="SHEL.L")


def test_filing_coverage_kgf_statutory_with_ceo_appointment_gap_not_outstanding(tmp_path: Path):
    """eng-20261023-03: bodied statutory pack + CEO RNS stub must not pin gap-closure."""
    from value_investor.research.ingest_improvement import (
        _filing_coverage,
        _has_outstanding_ingest_gap,
    )
    from value_investor.research.store import ResearchStore

    output_dir = tmp_path / "output"
    filings_dir = output_dir / "research" / "KGF.L" / "sources" / "filings"
    filings_dir.mkdir(parents=True)
    (filings_dir / "filings_index.json").write_text(
        json.dumps(
            {
                "summary": {
                    "total": 4,
                    "annual": 1,
                    "interim": 1,
                    "trading_update": 1,
                    "with_body": 3,
                    "period_coverage": {
                        "annual": {"total": 1, "with_body": 1},
                        "interim": {"total": 1, "with_body": 1},
                        "trading_update": {"total": 1, "with_body": 1},
                    },
                },
                "filings": [
                    {"id": "fy", "period": "annual", "has_body": True},
                    {"id": "h1", "period": "interim", "has_body": True},
                    {"id": "tu", "period": "trading_update", "has_body": True},
                    {
                        "id": "ceo",
                        "period": "other",
                        "headline": "Kingfisher Appoints New CEO",
                        "has_body": False,
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    store = ResearchStore(output_dir)
    coverage = _filing_coverage(store, "KGF.L", output_dir)
    assert coverage["indexed_without_body"] == 0
    assert not _has_outstanding_ingest_gap(coverage, ticker="KGF.L")


def test_filing_coverage_kgf_missing_interim_listing_flags_gap(tmp_path: Path):
    """eng-20260922-03: bodied FY without indexed H1 must stay on ingest-improvement queue."""
    from value_investor.research.ingest_improvement import (
        _filing_coverage,
        _has_outstanding_ingest_gap,
    )
    from value_investor.research.store import ResearchStore

    output_dir = tmp_path / "output"
    filings_dir = output_dir / "research" / "KGF.L" / "sources" / "filings"
    filings_dir.mkdir(parents=True)
    (filings_dir / "filings_index.json").write_text(
        json.dumps(
            {
                "summary": {
                    "total": 1,
                    "annual": 1,
                    "interim": 0,
                    "with_body": 1,
                    "period_coverage": {
                        "annual": {"total": 1, "with_body": 1},
                        "interim": {"total": 0, "with_body": 0},
                    },
                },
                "filings": [
                    {
                        "id": "fy",
                        "period": "annual",
                        "has_body": True,
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    store = ResearchStore(output_dir)
    coverage = _filing_coverage(store, "KGF.L", output_dir)
    assert coverage["filings_interim"] == 0
    assert coverage["annual_with_body"] == 1
    assert _has_outstanding_ingest_gap(coverage, ticker="KGF.L")


def test_select_ingest_improvement_targets_prioritises_missing_interim_listing(tmp_path: Path):
    """eng-20261101-04: FY-with-body / no H1 index row must rank for listing refresh."""
    from value_investor.research.ingest_improvement import (
        UK_STATUTORY_INTERIM_LISTING_PRIORITY_BONUS,
    )

    output_dir = tmp_path / "output"
    filings_dir = output_dir / "research" / "KGF.L" / "sources" / "filings"
    filings_dir.mkdir(parents=True)
    (filings_dir / "filings_index.json").write_text(
        json.dumps(
            {
                "summary": {
                    "total": 1,
                    "annual": 1,
                    "interim": 0,
                    "with_body": 1,
                    "period_coverage": {
                        "annual": {"total": 1, "with_body": 1},
                        "interim": {"total": 0, "with_body": 0},
                    },
                },
                "filings": [{"id": "fy", "period": "annual", "has_body": True}],
            }
        ),
        encoding="utf-8",
    )

    targets = select_ingest_improvement_targets(
        [_report("KGF.L", "Kingfisher plc", signal="buy")],
        output_dir=output_dir,
        suggestions_path=tmp_path / "missing.json",
        max_targets=1,
        require_outstanding_gaps=True,
    )

    assert len(targets) == 1
    assert targets[0].ticker == "KGF.L"
    assert targets[0].priority_score >= UK_STATUTORY_INTERIM_LISTING_PRIORITY_BONUS


def test_select_ingest_improvement_targets_prioritises_buy_tier_overlay_unwired(tmp_path: Path):
    """Buy-tier rows without research_verdict stay on the deepen queue when coverage is full."""
    from value_investor.research.ingest_improvement import BUY_TIER_OVERLAY_UNWIRED_PRIORITY_BONUS

    output_dir = tmp_path / "output"
    filings_dir = output_dir / "research" / "RKT.L" / "sources" / "filings"
    filings_dir.mkdir(parents=True)
    (filings_dir / "filings_index.json").write_text(
        json.dumps(
            {
                "summary": {"total": 2, "annual": 1, "interim": 1, "with_body": 2},
                "filings": [
                    {"id": "fy", "period": "annual", "has_body": True},
                    {"id": "h1", "period": "interim", "has_body": True},
                ],
            }
        ),
        encoding="utf-8",
    )

    azn_dir = output_dir / "research" / "AZN.L" / "sources" / "filings"
    azn_dir.mkdir(parents=True)
    (azn_dir / "filings_index.json").write_text(
        json.dumps(
            {
                "summary": {"total": 2, "annual": 1, "interim": 1, "with_body": 2},
                "filings": [
                    {"id": "fy", "period": "annual", "has_body": True},
                    {"id": "h1", "period": "interim", "has_body": True},
                ],
            }
        ),
        encoding="utf-8",
    )
    wired = _report("AZN.L", "AstraZeneca", signal="buy")
    wired.research_verdict = "accumulate"
    unwired = _report("RKT.L", "Reckitt Benckiser", signal="buy")

    targets = select_ingest_improvement_targets(
        [unwired, wired],
        output_dir=output_dir,
        suggestions_path=tmp_path / "missing.json",
        max_targets=1,
    )

    assert len(targets) == 1
    assert targets[0].ticker == "RKT.L"
    assert targets[0].priority_score >= BUY_TIER_OVERLAY_UNWIRED_PRIORITY_BONUS


def test_select_ingest_improvement_targets_prioritises_thin_filings(tmp_path: Path):
    output_dir = tmp_path / "output"
    suggestions_path = tmp_path / "suggestions.json"
    suggestions_path.write_text(
        json.dumps(
            {
                "suggestions": [
                    {
                        "ticker": "BT-A.L",
                        "area": "ingest",
                        "priority": "high",
                        "suggestion": "Fetch Investegate/LSE RNS direct HTML",
                    },
                    {
                        "ticker": "RIO.L",
                        "area": "scoring",
                        "priority": "medium",
                        "suggestion": "Ignore me",
                    },
                ]
            }
        ),
        encoding="utf-8",
    )

    bt_sources = output_dir / "research" / "BT-A.L" / "sources" / "filings"
    bt_sources.mkdir(parents=True)
    (bt_sources / "filings_index.json").write_text(
        json.dumps(
            {
                "summary": {"total": 5, "annual": 5, "interim": 0, "with_body": 0},
                "filings": [{"has_body": False}] * 5,
            }
        ),
        encoding="utf-8",
    )

    targets = select_ingest_improvement_targets(
        [_report("BT-A.L", "BT Group")],
        output_dir=output_dir,
        suggestions_path=suggestions_path,
        max_targets=2,
    )

    assert len(targets) == 1
    assert targets[0].ticker == "BT-A.L"
    assert targets[0].indexed_without_body == 5
    assert targets[0].ingest_suggestion_count == 1


def test_select_ingest_improvement_targets_prioritizes_body_gap_batch(tmp_path: Path):
    """Batch-pinned buy-tier tickers with indexed-without-body gaps rank ahead of peers."""
    output_dir = tmp_path / "output"

    def _write_index(ticker: str, *, without_body: int, with_body: int) -> None:
        filings_dir = output_dir / "research" / ticker / "sources" / "filings"
        filings_dir.mkdir(parents=True)
        rows = [{"has_body": False}] * without_body + [{"has_body": True}] * with_body
        (filings_dir / "filings_index.json").write_text(
            json.dumps(
                {
                    "summary": {
                        "total": len(rows),
                        "annual": without_body,
                        "interim": 0,
                        "with_body": with_body,
                    },
                    "filings": rows,
                }
            ),
            encoding="utf-8",
        )

    _write_index("ITV.L", without_body=5, with_body=1)
    _write_index("OTHER.L", without_body=5, with_body=1)

    targets = select_ingest_improvement_targets(
        [
            _report("OTHER.L", "Other plc", signal="buy"),
            _report("ITV.L", "ITV plc", signal="buy"),
        ],
        output_dir=output_dir,
        suggestions_path=tmp_path / "missing.json",
        max_targets=2,
    )

    assert targets[0].ticker == "ITV.L"
    assert targets[0].ticker in BODY_GAP_BATCH_TICKERS
    assert targets[0].priority_score > targets[1].priority_score


def test_rat_l_form_83_stubs_do_not_count_as_low_penetration_pack(tmp_path: Path):
    """eng-20260923-02: RAT.L statutory pack bodied; Form 8.3 audit rows must not reopen gaps."""
    output_dir = tmp_path / "output"
    filings_dir = output_dir / "research" / "RAT.L" / "sources" / "filings"
    filings_dir.mkdir(parents=True)
    material = (
        [
            {
                "headline": "Companies House accounts — group",
                "has_body": True,
                "period": "annual",
                "source": "companies_house",
            }
            for _ in range(4)
        ]
        + [
            {
                "headline": "Companies House accounts — interim",
                "has_body": True,
                "period": "interim",
                "source": "companies_house",
            }
        ]
        + [
            {
                "headline": "Total Voting Rights",
                "has_body": True,
                "period": "other",
                "source": "investegate_direct",
            }
            for _ in range(5)
        ]
    )
    form_83 = [
        {
            "headline": "Form 8.3 - NextEnergy Solar Fund Limited",
            "has_body": False,
            "period": "other",
            "source": "investegate_direct",
            "entity_type": "holding_disclosure",
            "url": "https://www.investegate.co.uk/announcement/gnw/rathbones-group--rat/form-8-3-nextenergy-solar-fund-limited/9737162",
        }
        for _ in range(46)
    ]
    filings = material + form_83
    (filings_dir / "filings_index.json").write_text(
        json.dumps(
            {
                "summary": {
                    "total": len(filings),
                    "annual": 4,
                    "interim": 1,
                    "with_body": 10,
                },
                "filings": filings,
            }
        ),
        encoding="utf-8",
    )
    store = ResearchStore(output_dir)
    coverage = _filing_coverage(store, "RAT.L", output_dir)
    assert coverage["material_filings_total"] == 10
    assert coverage["material_filings_with_body"] == 10
    assert _is_low_penetration_pack(coverage, ticker="RAT.L") is False
    assert _has_outstanding_ingest_gap(coverage, ticker="RAT.L") is False


def test_select_ingest_improvement_targets_prioritises_low_penetration_batch(tmp_path: Path):
    """Low-penetration buy-tier packs rank ahead of peers with similar indexed gaps."""
    output_dir = tmp_path / "output"

    def _write_index(ticker: str, *, total: int, with_body: int) -> None:
        filings_dir = output_dir / "research" / ticker / "sources" / "filings"
        filings_dir.mkdir(parents=True)
        rows = [{"has_body": True}] * with_body + [{"has_body": False}] * (total - with_body)
        (filings_dir / "filings_index.json").write_text(
            json.dumps(
                {
                    "summary": {
                        "total": total,
                        "annual": total,
                        "interim": 0,
                        "with_body": with_body,
                    },
                    "filings": rows,
                }
            ),
            encoding="utf-8",
        )

    _write_index("MEGP.L", total=61, with_body=16)
    _write_index("OTHER.L", total=61, with_body=25)

    targets = select_ingest_improvement_targets(
        [
            _report("OTHER.L", "Other plc", signal="buy"),
            _report("MEGP.L", "ME Group International plc", signal="buy"),
        ],
        output_dir=output_dir,
        suggestions_path=tmp_path / "missing.json",
        max_targets=2,
    )

    assert targets[0].ticker == "MEGP.L"
    assert targets[0].ticker in LOW_PENETRATION_BATCH_TICKERS
    assert targets[0].priority_score > targets[1].priority_score
    assert targets[0].filings_with_body == 16
    assert targets[0].filings_total == 61


def test_select_ingest_improvement_targets_require_gaps_skips_suggestion_rich_full_coverage(
    tmp_path: Path,
):
    """Trials should not pick high-suggestion tickers with no indexed/period gaps."""
    output_dir = tmp_path / "output"
    suggestions_path = tmp_path / "suggestions.json"
    suggestions_path.write_text(
        json.dumps(
            {
                "suggestions": [
                    {
                        "ticker": "MEGP.L",
                        "area": "ingest",
                        "priority": "high",
                        "title": f"suggestion {idx}",
                    }
                    for idx in range(10)
                ]
                + [
                    {
                        "ticker": "VCT.L",
                        "area": "ingest",
                        "priority": "medium",
                        "title": "one gap",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    megp_sources = output_dir / "research" / "MEGP.L" / "sources" / "filings"
    megp_sources.mkdir(parents=True)
    (megp_sources / "filings_index.json").write_text(
        json.dumps(
            {
                "summary": {
                    "total": 4,
                    "annual": 2,
                    "interim": 2,
                    "trading_update": 0,
                    "with_body": 4,
                },
                "filings": [
                    {"period": "annual", "has_body": True},
                    {"period": "annual", "has_body": True},
                    {"period": "interim", "has_body": True},
                    {"period": "interim", "has_body": True},
                ],
            }
        ),
        encoding="utf-8",
    )
    vct_sources = output_dir / "research" / "VCT.L" / "sources" / "filings"
    vct_sources.mkdir(parents=True)
    (vct_sources / "filings_index.json").write_text(
        json.dumps(
            {
                "summary": {"total": 3, "annual": 1, "interim": 1, "with_body": 2},
                "filings": [
                    {"period": "annual", "has_body": True},
                    {"period": "interim", "has_body": True},
                    {"period": "trading_update", "has_body": False},
                ],
            }
        ),
        encoding="utf-8",
    )

    all_targets = select_ingest_improvement_targets(
        [_report("MEGP.L", "ME Group"), _report("VCT.L", "Victrex", signal="buy")],
        output_dir=output_dir,
        suggestions_path=suggestions_path,
        max_targets=1,
    )
    assert all_targets[0].ticker == "MEGP.L"

    gap_targets = select_ingest_improvement_targets(
        [_report("MEGP.L", "ME Group"), _report("VCT.L", "Victrex", signal="buy")],
        output_dir=output_dir,
        suggestions_path=suggestions_path,
        max_targets=1,
        require_outstanding_gaps=True,
    )
    assert len(gap_targets) == 1
    assert gap_targets[0].ticker == "VCT.L"


def test_select_ingest_improvement_targets_keeps_thin_zero_body_memo_with_require_gaps(
    tmp_path: Path, monkeypatch
):
    """eng-20260927-04: gap-closure trials still deepen thin shells with memo_bodies=0."""
    output_dir = tmp_path / "output"
    library_root = tmp_path / "docs/data/library/markets/euro_depth/screen/research/AGS.BR"
    filings_dir = library_root / "sources/filings"
    filings_dir.mkdir(parents=True)
    (filings_dir / "filings_index.json").write_text(
        json.dumps(
            {
                "summary": {"total": 2, "with_body": 0},
                "filings": [
                    {"period": "annual", "has_body": False},
                    {"period": "interim", "has_body": False},
                ],
            }
        ),
        encoding="utf-8",
    )
    (library_root / "research.json").write_text(
        json.dumps(
            {
                "ticker": "AGS.BR",
                "memo_quality": {"grade": "adequate", "filings_with_body": 0},
                "source_counts": {"filings_with_body": 0},
                "research_verdict": "accumulate",
            }
        ),
        encoding="utf-8",
    )
    full_coverage = output_dir / "research" / "MEGP.L" / "sources" / "filings"
    full_coverage.mkdir(parents=True)
    (full_coverage / "filings_index.json").write_text(
        json.dumps(
            {
                "summary": {"total": 4, "annual": 2, "interim": 2, "with_body": 4},
                "filings": [
                    {"period": "annual", "has_body": True},
                    {"period": "annual", "has_body": True},
                    {"period": "interim", "has_body": True},
                    {"period": "interim", "has_body": True},
                ],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    gap_targets = select_ingest_improvement_targets(
        [_report("AGS.BR", "Ageas"), _report("MEGP.L", "ME Group")],
        output_dir=output_dir,
        suggestions_path=tmp_path / "missing.json",
        max_targets=1,
        require_outstanding_gaps=True,
    )
    assert len(gap_targets) == 1
    assert gap_targets[0].ticker == "AGS.BR"


def test_select_ingest_improvement_targets_prioritises_unmeasured_over_thin_indexed(
    tmp_path: Path,
):
    output_dir = tmp_path / "output"
    measured_sources = output_dir / "research" / "MEGP.L" / "sources" / "filings"
    measured_sources.mkdir(parents=True)
    (measured_sources / "filings_index.json").write_text(
        json.dumps(
            {
                "summary": {"total": 8, "annual": 8, "interim": 0, "with_body": 2},
                "filings": [{"has_body": True}] * 2 + [{"has_body": False}] * 6,
            }
        ),
        encoding="utf-8",
    )

    targets = select_ingest_improvement_targets(
        [
            _report("MEGP.L", "ME Group International plc"),
            _report("NEW.L", "Newco plc", signal="buy"),
        ],
        output_dir=output_dir,
        suggestions_path=tmp_path / "missing.json",
        max_targets=1,
    )

    assert len(targets) == 1
    assert targets[0].ticker == "NEW.L"
    assert targets[0].filings_total == 0


def test_select_ingest_improvement_targets_uses_library_research_path(tmp_path: Path, monkeypatch):
    output_dir = tmp_path / "output"
    library_index = (
        tmp_path
        / "docs/data/library/markets/aim/screen/research/BREE.L/sources/filings/filings_index.json"
    )
    library_index.parent.mkdir(parents=True)
    library_index.write_text(
        json.dumps(
            {
                "summary": {"total": 20, "annual": 0, "interim": 0, "with_body": 0},
                "filings": [{"has_body": False}] * 20,
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.chdir(tmp_path)
    targets = select_ingest_improvement_targets(
        [_report("BREE.L", "Breedon Group")],
        output_dir=output_dir,
        suggestions_path=tmp_path / "missing.json",
        max_targets=3,
    )

    assert len(targets) == 1
    assert targets[0].ticker == "BREE.L"
    assert targets[0].filings_total == 20
    assert targets[0].indexed_without_body == 20


def test_planned_sources_prioritises_companies_house_for_uk_zero_bodies():
    inventory = {
        "thin": ["filings_bodies"],
        "filings_summary": {"with_body": 0, "total": 5},
    }
    planned = _planned_sources_for_ticker(
        ticker="BT-A.L",
        market="ftse350",
        inventory=inventory,
        ingest_suggestions=[],
        filings_with_body=0,
    )
    assert planned
    assert planned[0]["id"] == "companies_house_accounts"


def test_format_ingest_improvement_text():
    summary = IngestImprovementSummary(
        targets=[
            IngestImprovementTarget(
                ticker="BT-A.L",
                name="BT Group",
                signal="strong_buy",
                filings_total=5,
                filings_with_body=0,
                indexed_without_body=5,
                ingest_suggestion_count=1,
            )
        ],
        results=[
            {
                "ticker": "BT-A.L",
                "with_body_before": 0,
                "with_body_after": 2,
                "improved": True,
                "planned_sources": ["investegate_rns_full"],
            }
        ],
        improved=1,
    )
    text = format_ingest_improvement_text(summary)
    assert text is not None
    assert "BT-A.L" in text
    assert "0 → 2" in text


def test_ingest_improvement_installs_fetch_cashflow_fallback():
    from value_investor import fetch as fetch_mod

    assert getattr(fetch_mod.fetch_company_metrics, "_cashflow_fallback_installed", False)


@patch("value_investor.research.ingest_improvement.refresh_sources_yahoo_cashflow_metrics")
@patch("value_investor.research.ingest_improvement.fetch_filings_ir_allowlist", return_value=[])
@patch("value_investor.research.ingest_improvement.deepen_thin_filings_if_needed")
@patch("value_investor.research.ingest_improvement.execute_planned_alternate_sources")
@patch("value_investor.research.ingest_improvement.ingest_research_sources")
@patch("value_investor.research.ingest_improvement.sanitize_filings_index")
@patch("value_investor.research.ingest_improvement.bootstrap_buy_tier_research")
@patch("value_investor.research.ingest_improvement.refetch_uk_primary_filing_bodies")
def test_eng_20261129_02_ingest_improvement_refreshes_yahoo_cashflow_metrics(
    mock_primary_refetch,
    mock_bootstrap,
    mock_sanitize,
    mock_ingest_sources,
    mock_alternate,
    mock_deepen,
    mock_ir_allowlist,
    mock_refresh_cashflow,
    tmp_path: Path,
):
    """Ingest improvement must mirror OCF onto financials_annual for fetch backfill."""
    output_dir = tmp_path / "output"
    sources = output_dir / "research" / "MEGP.L" / "sources"
    sources.mkdir(parents=True)
    (sources / "filings").mkdir()
    (sources / "filings" / "filings_index.json").write_text(
        json.dumps({"summary": {"total": 0, "with_body": 0}, "filings": []}),
        encoding="utf-8",
    )
    mock_ingest_sources.return_value = {"filings_summary": {"with_body": 0, "total": 0}}
    mock_alternate.return_value = {"fetched": 0}
    mock_deepen.return_value = {"skipped": True}
    mock_primary_refetch.return_value = {
        "companies_house": {},
        "rns": {},
        "residual": {},
        "fetched": 0,
    }
    mock_refresh_cashflow.return_value = {
        "updated": True,
        "operating_cashflow": 90_762_000.0,
        "ticker": "MEGP.L",
    }

    summary = run_ingest_improvement_pass(
        reports=[_report("MEGP.L", "ME Group International plc")],
        output_dir=output_dir,
        market="ftse350",
        max_targets=1,
        suggestions_path=tmp_path / "missing.json",
        discovery_scan=False,
    )

    mock_refresh_cashflow.assert_called_once()
    assert mock_refresh_cashflow.call_args.kwargs["ticker"] == "MEGP.L"
    assert summary.results[0]["yahoo_cashflow_metrics_refresh"]["updated"] is True


def test_intensive_refetch_before_source_ingest_only_for_pins():
    assert _intensive_refetch_before_source_ingest(
        intensive_gap_closure=True,
        require_outstanding_gaps=True,
        pin_tickers=["ITV.L"],
    )
    assert not _intensive_refetch_before_source_ingest(
        intensive_gap_closure=False,
        require_outstanding_gaps=False,
        pin_tickers=None,
    )


@patch("value_investor.research.ingest_improvement.fetch_filings_ir_allowlist", return_value=[])
@patch("value_investor.research.ingest_improvement.deepen_thin_filings_if_needed")
@patch("value_investor.research.ingest_improvement.execute_planned_alternate_sources")
@patch("value_investor.research.ingest_improvement.ingest_research_sources")
@patch("value_investor.research.ingest_improvement.sanitize_filings_index")
@patch("value_investor.research.ingest_improvement.bootstrap_buy_tier_research")
@patch("value_investor.research.ingest_improvement.refetch_uk_primary_filing_bodies")
def test_intensive_pin_refetches_before_slow_source_ingest(
    mock_primary_refetch,
    mock_bootstrap,
    mock_sanitize,
    mock_ingest_sources,
    mock_alternate,
    mock_deepen,
    mock_ir_allowlist,
    tmp_path: Path,
):
    """eng-20261113-02: gap-closure pins must refetch before CH/news deepen exhausts budget."""
    import time

    output_dir = tmp_path / "output"
    sources = output_dir / "research" / "ITV.L" / "sources" / "filings"
    sources.mkdir(parents=True)
    (sources / "filings_index.json").write_text(
        json.dumps(
            {
                "summary": {"total": 2, "with_body": 1, "trading_update": 1},
                "filings": [
                    {
                        "id": "7eca999143e33602",
                        "source": "investegate_direct",
                        "headline": "ITV plc Q3 Trading Update",
                        "url": "https://www.investegate.co.uk/announcement/rns/itv--itv/itv-plc-q3-trading-update-/9868646",
                        "period": "trading_update",
                        "has_body": False,
                    },
                    {
                        "id": "29bdb56d3cedb539",
                        "source": "investegate_direct",
                        "headline": "ITV plc Full Year Results 2025",
                        "has_body": True,
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    call_order: list[str] = []

    def _slow_ingest(**kwargs):  # noqa: ARG001
        call_order.append("ingest_sources")
        time.sleep(0.05)
        return {"filings_summary": {"with_body": 1, "total": 2}}

    def _refetch(*args, **kwargs):  # noqa: ARG001
        call_order.append("primary_refetch")
        return {
            "companies_house": {"attempted": 0, "fetched": 0},
            "rns": {
                "investegate": {"attempted": 1, "fetched": 1, "with_body_after": 2},
                "ticker_rns": {"attempted": 0, "fetched": 0, "with_body_after": 2},
                "attempted": 1,
                "fetched": 1,
                "with_body_before": 1,
                "with_body_after": 2,
            },
            "residual": {"attempted": 0, "fetched": 0},
            "attempted": 1,
            "fetched": 1,
            "with_body_before": 1,
            "with_body_after": 2,
        }

    mock_ingest_sources.side_effect = _slow_ingest
    mock_primary_refetch.side_effect = _refetch
    mock_alternate.return_value = {"fetched": 0}
    mock_deepen.return_value = {"skipped": True, "reason": "sufficient_bodies"}

    summary = run_ingest_improvement_pass(
        reports=[_report("ITV.L", "ITV plc")],
        output_dir=output_dir,
        market="ftse350",
        max_targets=1,
        suggestions_path=tmp_path / "missing.json",
        require_outstanding_gaps=True,
        pin_tickers=["ITV.L"],
        intensive_gap_closure=True,
        discovery_scan=False,
    )

    assert call_order.index("primary_refetch") < call_order.index("ingest_sources")
    assert summary.results[0]["investegate_refetch"]["attempted"] == 1
    assert summary.results[0]["investegate_refetch"]["fetched"] == 1


@patch("value_investor.research.ingest_improvement.fetch_filings_ir_allowlist", return_value=[])
@patch("value_investor.research.ingest_improvement.deepen_thin_filings_if_needed")
@patch("value_investor.research.ingest_improvement.execute_planned_alternate_sources")
@patch("value_investor.research.ingest_improvement.ingest_research_sources")
@patch("value_investor.research.ingest_improvement.sanitize_filings_index")
@patch("value_investor.research.ingest_improvement.bootstrap_buy_tier_research")
@patch("value_investor.research.ingest_improvement.refetch_uk_primary_filing_bodies")
def test_intensive_pin_keeps_refetch_stats_when_source_ingest_raises(
    mock_primary_refetch,
    mock_bootstrap,
    mock_sanitize,
    mock_ingest_sources,
    mock_alternate,
    mock_deepen,
    mock_ir_allowlist,
    tmp_path: Path,
):
    """eng-20261113-03: igc-20261113-02 chain 2 — Yahoo failure must not yield 0/0 refetch stats."""
    output_dir = tmp_path / "output"
    sources = output_dir / "research" / "ITV.L" / "sources" / "filings"
    sources.mkdir(parents=True)
    (sources / "filings_index.json").write_text(
        json.dumps(
            {
                "summary": {"total": 2, "with_body": 1, "trading_update": 1},
                "filings": [
                    {
                        "id": "7eca999143e33602",
                        "source": "investegate_direct",
                        "headline": "ITV plc Q3 Trading Update",
                        "url": "https://www.investegate.co.uk/announcement/rns/itv--itv/itv-plc-q3-trading-update-/9868646",
                        "period": "trading_update",
                        "has_body": False,
                    },
                    {
                        "id": "29bdb56d3cedb539",
                        "source": "investegate_direct",
                        "headline": "ITV plc Full Year Results 2025",
                        "has_body": True,
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    mock_ingest_sources.side_effect = RuntimeError("*** YAHOO! FINANCE IS CURRENTLY DOWN! ***")
    mock_alternate.return_value = {"fetched": 0}
    mock_deepen.return_value = {"skipped": True, "reason": "sufficient_bodies"}
    mock_primary_refetch.return_value = {
        "companies_house": {"attempted": 0, "fetched": 0},
        "rns": {
            "investegate": {"attempted": 1, "fetched": 1, "with_body_after": 2},
            "ticker_rns": {"attempted": 0, "fetched": 0, "with_body_after": 2},
            "attempted": 1,
            "fetched": 1,
            "with_body_before": 1,
            "with_body_after": 2,
        },
        "residual": {"attempted": 0, "fetched": 0},
        "attempted": 1,
        "fetched": 1,
        "with_body_before": 1,
        "with_body_after": 2,
    }

    summary = run_ingest_improvement_pass(
        reports=[_report("ITV.L", "ITV plc")],
        output_dir=output_dir,
        market="ftse350",
        max_targets=1,
        suggestions_path=tmp_path / "missing.json",
        require_outstanding_gaps=True,
        pin_tickers=["ITV.L"],
        intensive_gap_closure=True,
        discovery_scan=False,
    )

    mock_primary_refetch.assert_called_once()
    assert summary.results
    assert summary.results[0]["ticker"] == "ITV.L"
    assert summary.results[0]["investegate_refetch"]["attempted"] == 1
    assert summary.results[0]["investegate_refetch"]["fetched"] == 1
    assert any("YAHOO" in err for err in summary.errors)

    from value_investor.ingest_gap_closure import _refetch_stats_from_improvement_row

    stats = _refetch_stats_from_improvement_row(summary.results[0])
    assert stats["attempted"] >= 1
    assert stats["fetched"] >= 1


@patch("value_investor.research.ingest_improvement.deepen_thin_filings_if_needed")
@patch("value_investor.research.ingest_improvement.execute_planned_alternate_sources")
@patch("value_investor.research.ingest_improvement.ingest_research_sources")
@patch("value_investor.research.ingest_improvement.sanitize_filings_index")
@patch("value_investor.research.ingest_improvement.bootstrap_buy_tier_research")
@patch("value_investor.research.ingest_improvement.refetch_uk_primary_filing_bodies")
def test_ingest_improvement_refetches_when_partial_bodies(
    mock_primary_refetch,
    mock_bootstrap,
    mock_sanitize,
    mock_ingest_sources,
    mock_alternate,
    mock_deepen,
    tmp_path: Path,
):
    output_dir = tmp_path / "output"
    sources = output_dir / "research" / "RIO.L" / "sources" / "filings"
    sources.mkdir(parents=True)
    filings = [{"has_body": True}] * 10 + [{"has_body": False}] * 5
    (sources / "filings_index.json").write_text(
        json.dumps(
            {
                "summary": {"total": 15, "with_body": 10},
                "filings": filings,
            }
        ),
        encoding="utf-8",
    )
    mock_ingest_sources.return_value = {"filings_summary": {"with_body": 10}}
    mock_alternate.return_value = {"fetched": 0}
    mock_deepen.return_value = {"skipped": True, "reason": "sufficient_bodies"}
    mock_primary_refetch.return_value = {
        "companies_house": {"fetched": 1, "with_body_after": 11},
        "rns": {
            "investegate": {"fetched": 2, "with_body_after": 12},
            "ticker_rns": {"fetched": 0, "with_body_after": 12},
            "fetched": 2,
            "with_body_before": 10,
            "with_body_after": 12,
        },
        "fetched": 3,
        "with_body_before": 10,
        "with_body_after": 12,
    }

    summary = run_ingest_improvement_pass(
        reports=[_report("RIO.L", "Rio Tinto Group")],
        output_dir=output_dir,
        market="ftse350",
        max_targets=1,
        suggestions_path=tmp_path / "missing.json",
    )

    mock_primary_refetch.assert_called_once()
    assert summary.results[0]["indexed_refetch"]["fetched"] == 2
    assert summary.results[0]["investegate_refetch"]["fetched"] == 2
    assert summary.results[0]["ch_refetch"]["fetched"] == 1


@patch("value_investor.research.ingest_improvement.bootstrap_buy_tier_research")
def test_run_ingest_improvement_pass_passes_bootstrap_seed_cap(mock_bootstrap, tmp_path: Path):
    output_dir = tmp_path / "output"
    run_ingest_improvement_pass(
        reports=[_report("NEW.L", "Newco plc", signal="buy")],
        output_dir=output_dir,
        suggestions_path=tmp_path / "missing.json",
        bootstrap_seed_cap=3,
        max_targets=0,
    )
    mock_bootstrap.assert_called_once()
    assert mock_bootstrap.call_args.kwargs["seed_cap"] == 3


@patch("value_investor.research.ingest_improvement.deepen_thin_filings_if_needed")
@patch("value_investor.research.ingest_improvement.execute_planned_alternate_sources")
@patch("value_investor.research.ingest_improvement.ingest_research_sources")
@patch("value_investor.research.ingest_improvement.sanitize_filings_index")
@patch("value_investor.research.ingest_improvement.bootstrap_buy_tier_research")
def test_run_ingest_improvement_pass_stops_at_runtime_budget(
    mock_bootstrap,
    mock_sanitize,
    mock_ingest_sources,
    mock_alternate,
    mock_deepen,
    tmp_path: Path,
):
    output_dir = tmp_path / "output"
    for ticker in ("AAA.L", "BBB.L"):
        sources = output_dir / "research" / ticker / "sources" / "filings"
        sources.mkdir(parents=True)
        (sources / "filings_index.json").write_text(
            json.dumps({"summary": {"total": 0, "with_body": 0}, "filings": []}),
            encoding="utf-8",
        )
    mock_ingest_sources.return_value = {"filings_summary": {"with_body": 0}}
    mock_alternate.return_value = {"fetched": 0}
    mock_deepen.return_value = {"skipped": True, "reason": "sufficient_bodies"}

    summary = run_ingest_improvement_pass(
        reports=[
            _report("AAA.L", "Alpha plc"),
            _report("BBB.L", "Beta plc"),
        ],
        output_dir=output_dir,
        max_targets=2,
        suggestions_path=tmp_path / "missing.json",
        max_runtime_seconds=0,
        backlog_path=tmp_path / "ingest_backlog.json",
    )

    assert summary.runtime_cutoff is True
    assert summary.partial is True
    assert summary.targets_planned == 2
    assert summary.targets_completed == 0
    assert summary.targets_deferred == 2
    assert len(summary.results) == 0
    mock_ingest_sources.assert_not_called()


def test_ticker_deadline_budget_uses_tighter_cap():
    started = 1_000.0
    assert ticker_deadline_budget(
        started,
        max_runtime_seconds=None,
        per_ticker_max_seconds=None,
        now=started,
    ) == (None, None)
    assert ticker_deadline_budget(
        started,
        max_runtime_seconds=0,
        per_ticker_max_seconds=320,
        now=started,
    ) == (320.0, "per_ticker_budget")
    assert ticker_deadline_budget(
        started,
        max_runtime_seconds=3600,
        per_ticker_max_seconds=None,
        now=started + 100,
    ) == (3500.0, "runtime_budget")
    assert ticker_deadline_budget(
        started,
        max_runtime_seconds=3600,
        per_ticker_max_seconds=320,
        now=started + 3400,
    ) == (200.0, "runtime_budget")
    assert ticker_deadline_budget(
        started,
        max_runtime_seconds=3600,
        per_ticker_max_seconds=320,
        now=started + 100,
    ) == (320.0, "per_ticker_budget")


@patch("value_investor.research.ingest_improvement.deepen_thin_filings_if_needed")
@patch("value_investor.research.ingest_improvement.execute_planned_alternate_sources")
@patch("value_investor.research.ingest_improvement.ingest_research_sources")
@patch("value_investor.research.ingest_improvement.sanitize_filings_index")
@patch("value_investor.research.ingest_improvement.bootstrap_buy_tier_research")
def test_run_ingest_improvement_pass_aborts_slow_ticker_and_continues(
    mock_bootstrap,
    mock_sanitize,
    mock_ingest_sources,
    mock_alternate,
    mock_deepen,
    tmp_path: Path,
):
    import time

    output_dir = tmp_path / "output"
    for ticker in ("AAA.L", "BBB.L"):
        sources = output_dir / "research" / ticker / "sources" / "filings"
        sources.mkdir(parents=True)
        (sources / "filings_index.json").write_text(
            json.dumps({"summary": {"total": 0, "with_body": 0}, "filings": []}),
            encoding="utf-8",
        )

    def _slow_ingest(**kwargs):  # noqa: ARG001
        time.sleep(2)
        return {"filings_summary": {"with_body": 0}}

    mock_ingest_sources.side_effect = _slow_ingest
    mock_alternate.return_value = {"fetched": 0}
    mock_deepen.return_value = {"skipped": True, "reason": "sufficient_bodies"}

    summary = run_ingest_improvement_pass(
        reports=[
            _report("AAA.L", "Alpha plc"),
            _report("BBB.L", "Beta plc"),
        ],
        output_dir=output_dir,
        max_targets=2,
        suggestions_path=tmp_path / "missing.json",
        max_runtime_seconds=30,
        per_ticker_max_seconds=0.4,
        discovery_scan=False,
        backlog_path=tmp_path / "ingest_backlog.json",
    )

    assert mock_ingest_sources.call_count == 2
    assert summary.runtime_cutoff is False
    assert [row["ticker"] for row in summary.results] == ["AAA.L", "BBB.L"]
    assert all(row.get("ticker_budget_hit") for row in summary.results)
    assert all(row.get("cutoff_reason") == "per_ticker_budget" for row in summary.results)


@patch("value_investor.research.ingest_improvement.deepen_thin_filings_if_needed")
@patch("value_investor.research.ingest_improvement.execute_planned_alternate_sources")
@patch("value_investor.research.ingest_improvement.ingest_research_sources")
@patch("value_investor.research.ingest_improvement.sanitize_filings_index")
@patch("value_investor.research.ingest_improvement.bootstrap_buy_tier_research")
def test_run_ingest_improvement_pass_flushes_on_sigterm(
    mock_bootstrap,
    mock_sanitize,
    mock_ingest_sources,
    mock_alternate,
    mock_deepen,
    tmp_path: Path,
):
    import signal

    output_dir = tmp_path / "output"
    for ticker in ("AAA.L", "BBB.L"):
        sources = output_dir / "research" / ticker / "sources" / "filings"
        sources.mkdir(parents=True)
        (sources / "filings_index.json").write_text(
            json.dumps({"summary": {"total": 0, "with_body": 0}, "filings": []}),
            encoding="utf-8",
        )

    def _interrupt(**kwargs):  # noqa: ARG001
        signal.raise_signal(signal.SIGTERM)
        return {"filings_summary": {"with_body": 0}}

    mock_ingest_sources.side_effect = _interrupt
    mock_alternate.return_value = {"fetched": 0}
    mock_deepen.return_value = {"skipped": True, "reason": "sufficient_bodies"}

    summary = run_ingest_improvement_pass(
        reports=[
            _report("AAA.L", "Alpha plc"),
            _report("BBB.L", "Beta plc"),
        ],
        output_dir=output_dir,
        max_targets=2,
        suggestions_path=tmp_path / "missing.json",
        max_runtime_seconds=30,
        per_ticker_max_seconds=10,
        discovery_scan=False,
        backlog_path=tmp_path / "ingest_backlog.json",
    )

    assert mock_ingest_sources.call_count == 1
    assert summary.runtime_cutoff is True
    assert summary.partial is True
    assert summary.cutoff_reason == "sigterm"
    assert summary.targets_deferred == 2
    assert summary.results == []
    assert (output_dir / "ingest_improvement_summary.json").exists()


@patch("value_investor.research.ingest_improvement.deepen_thin_filings_if_needed")
@patch("value_investor.research.ingest_improvement.execute_planned_alternate_sources")
@patch("value_investor.research.ingest_improvement.refetch_ir_allowlist_filing_bodies")
@patch("value_investor.research.ingest_improvement.fetch_filings_ir_allowlist")
@patch("value_investor.research.ingest_improvement.refetch_uk_primary_filing_bodies")
@patch("value_investor.research.ingest_improvement.ingest_research_sources")
@patch("value_investor.research.ingest_improvement.sanitize_filings_index")
@patch("value_investor.research.ingest_improvement.bootstrap_buy_tier_research")
@pytest.mark.committed_data
def test_ingest_improvement_pass_attaches_screen_manifest_and_ir_metrics(
    mock_bootstrap,
    mock_sanitize,
    mock_ingest_sources,
    mock_primary_refetch,
    mock_ir_rows,
    mock_ir_refetch,
    mock_alternate,
    mock_deepen,
    tmp_path: Path,
):
    output_dir = tmp_path / "output"
    sources = output_dir / "research" / "MEGP.L" / "sources" / "filings"
    sources.mkdir(parents=True)
    (sources / "filings_index.json").write_text(
        json.dumps({"summary": {"total": 1, "with_body": 1}, "filings": []}),
        encoding="utf-8",
    )
    mock_ingest_sources.return_value = {"filings_summary": {"with_body": 1}}
    mock_primary_refetch.return_value = {
        "fetched": 0,
        "companies_house": {},
        "rns": {"investegate": {}, "ticker_rns": {}},
    }
    mock_ir_rows.return_value = [{"id": "ir_test", "source": "ir_allowlist"}]
    mock_ir_refetch.return_value = {"fetched": 0, "with_body_after": 1}
    mock_alternate.return_value = {"fetched": 0}
    mock_deepen.return_value = {"skipped": True, "reason": "sufficient_bodies"}

    summary = run_ingest_improvement_pass(
        reports=[_report("MEGP.L", "ME Group International plc")],
        output_dir=output_dir,
        market="ftse350",
        max_targets=1,
        suggestions_path=tmp_path / "missing.json",
    )

    assert len(summary.results) == 1
    row = summary.results[0]
    assert row["screen_run_manifest"]["attached"] is True
    assert (output_dir / "research" / "MEGP.L" / "sources" / "screen_run_manifest.json").exists()
    assert "ir_presentation_metrics" in row
    mock_ir_refetch.assert_called_once()
    assert mock_ir_refetch.call_args.kwargs.get("sources_dir") is not None


@patch("value_investor.research.ingest_improvement.deepen_thin_filings_if_needed")
@patch("value_investor.research.ingest_improvement.execute_planned_alternate_sources")
@patch("value_investor.research.ingest_improvement.refetch_ir_allowlist_filing_bodies")
@patch("value_investor.research.ingest_improvement.fetch_filings_ir_allowlist")
@patch("value_investor.research.ingest_improvement.refetch_uk_primary_filing_bodies")
@patch("value_investor.research.ingest_improvement.ingest_research_sources")
@patch("value_investor.research.ingest_improvement.sanitize_filings_index")
@patch("value_investor.research.ingest_improvement.bootstrap_buy_tier_research")
def test_eng_20261110_03_ingest_improvement_ir_presentation_metrics_from_refetch(
    mock_bootstrap,
    mock_sanitize,
    mock_ingest_sources,
    mock_primary_refetch,
    mock_ir_rows,
    mock_ir_refetch,
    mock_alternate,
    mock_deepen,
    tmp_path: Path,
):
    """eng-20261110-03: ingest-improvement uses presentation refetch metrics for HIK.L."""
    output_dir = tmp_path / "output"
    sources = output_dir / "research" / "HIK.L" / "sources" / "filings"
    sources.mkdir(parents=True)
    (sources / "filings_index.json").write_text(
        json.dumps({"summary": {"total": 1, "with_body": 0}, "filings": []}),
        encoding="utf-8",
    )
    mock_ingest_sources.return_value = {"filings_summary": {"with_body": 0}}
    mock_primary_refetch.return_value = {
        "fetched": 0,
        "companies_house": {},
        "rns": {"investegate": {}, "ticker_rns": {}},
    }
    mock_ir_rows.return_value = [{"id": "ir_hik", "source": "ir_allowlist"}]
    mock_ir_refetch.return_value = {
        "fetched": 1,
        "note": "refetch_ir_presentation_sources",
        "ir_presentation_metrics": {
            "bridge_count": 1,
            "segment_split_count": 1,
            "lease_maturity_count": 0,
            "mandatory": True,
        },
    }
    mock_alternate.return_value = {"fetched": 0}
    mock_deepen.return_value = {"skipped": True, "reason": "sufficient_bodies"}

    summary = run_ingest_improvement_pass(
        reports=[_report("HIK.L", "Hikma Pharmaceuticals PLC")],
        output_dir=output_dir,
        market="ftse350",
        max_targets=1,
        suggestions_path=tmp_path / "missing.json",
    )

    mock_ir_refetch.assert_called_once()
    call_kwargs = mock_ir_refetch.call_args.kwargs
    assert call_kwargs.get("sources_dir") == output_dir / "research" / "HIK.L" / "sources"
    row = summary.results[0]
    assert row["ir_presentation_metrics"]["segment_split_count"] == 1
    assert row["ir_refetch"]["note"] == "refetch_ir_presentation_sources"


@patch("value_investor.research.ingest_improvement.deepen_thin_filings_if_needed")
@patch("value_investor.research.ingest_improvement.execute_planned_alternate_sources")
@patch("value_investor.research.ingest_improvement.refetch_ir_allowlist_filing_bodies")
@patch("value_investor.research.ingest_improvement.fetch_filings_ir_allowlist")
@patch("value_investor.research.ingest_improvement.refetch_euro_filings_primary_bodies")
@patch("value_investor.research.ingest_improvement.ingest_research_sources")
@patch("value_investor.research.ingest_improvement.sanitize_filings_index")
@patch("value_investor.research.ingest_improvement.bootstrap_buy_tier_research")
def test_eng_20261202_04_ingest_improvement_stamps_gap_fill_source_map(
    mock_bootstrap,
    mock_sanitize,
    mock_ingest_sources,
    mock_euro_primary,
    mock_ir_rows,
    mock_ir_refetch,
    mock_alternate,
    mock_deepen,
    tmp_path: Path,
):
    """eng-20261202-04: gap_fill_source_map.json records IR refetch when deepen skips."""
    output_dir = tmp_path / "output"
    sources = output_dir / "research" / "OIZ.IR" / "sources"
    filings = sources / "filings"
    filings.mkdir(parents=True)
    (filings / "filings_index.json").write_text(
        json.dumps({"summary": {"total": 5, "with_body": 3}, "filings": []}),
        encoding="utf-8",
    )
    mock_ingest_sources.return_value = {"filings_summary": {"with_body": 3, "total": 5}}
    mock_euro_primary.return_value = {"fetched": 0, "ir_allowlist": {"fetched": 0}}
    mock_ir_rows.return_value = [{"id": "ir_oiz", "source": "ir_allowlist"}]
    mock_ir_refetch.return_value = {
        "fetched": 2,
        "note": "refetch_ir_presentation_sources",
        "mandatory": True,
        "ir_presentation_metrics": {"bridge_count": 1, "mandatory": True},
    }
    mock_alternate.return_value = {"fetched": 0}
    mock_deepen.return_value = {"skipped": True, "reason": "sufficient_bodies"}

    run_ingest_improvement_pass(
        reports=[_report("OIZ.IR", "Origin Enterprises plc")],
        output_dir=output_dir,
        market="iseq20",
        max_targets=1,
        suggestions_path=tmp_path / "missing.json",
    )

    map_path = sources / "gap_fill_source_map.json"
    assert map_path.exists()
    saved = json.loads(map_path.read_text(encoding="utf-8"))
    assert saved["ir_refetch"]["fetched"] == 2
    assert any(
        row.get("id") == "company_ir_presentation"
        for row in saved.get("planned_alternate_sources") or []
    )


@patch("value_investor.research.ingest_improvement.refetch_euro_filings_primary_bodies")
@patch("value_investor.research.ingest_improvement.fetch_filings_ir_allowlist")
def test_eng_20261203_01_ifx_de_euro_primary_refetch_prune_kwarg(
    mock_ir_rows,
    mock_euro_primary,
    tmp_path: Path,
):
    """eng-20261203-01: igc-20261126-01 IFX.DE 0/0 — euro primary must accept intensive prune kwarg."""
    sources = tmp_path / "sources"
    filings = sources / "filings"
    filings.mkdir(parents=True)
    (filings / "filings_index.json").write_text(
        json.dumps({"summary": {"total": 4, "with_body": 1}, "filings": []}),
        encoding="utf-8",
    )
    mock_ir_rows.return_value = [{"id": "ir_ifx", "source": "ir_allowlist"}]
    mock_euro_primary.return_value = {
        "attempted": 2,
        "fetched": 2,
        "with_body_before": 1,
        "with_body_after": 3,
        "residual": {"attempted": 0, "fetched": 0},
        "ir_allowlist": {"attempted": 2, "fetched": 2},
    }
    target = IngestImprovementTarget(
        ticker="IFX.DE",
        name="Infineon Technologies AG",
        signal="buy",
        indexed_without_body=3,
    )
    bundle = _run_improvement_primary_body_refetch(
        target=target,
        market="euro_depth",
        sources_dir=sources,
        target_max_bodies=5,
        prune_failed_residual_fetches=True,
        inventory={},
        before=1,
    )
    mock_euro_primary.assert_called_once()
    euro_kwargs = mock_euro_primary.call_args.kwargs
    assert euro_kwargs.get("prune_failed_residual_fetches") is True
    assert "prune_unfetchable_after_attempt" not in euro_kwargs
    assert int(bundle["ir_refetch"].get("attempted") or 0) >= 2


def test_eng_20261203_02_ifx_de_thin_body_pack_counts_as_outstanding_gap():
    """eng-20261203-02: IFX.DE thin statutory pack must stay eligible when iwb=0 (igc-20261126-01)."""
    coverage = {
        "filings_total": 1,
        "filings_annual": 1,
        "filings_interim": 0,
        "filings_trading_update": 0,
        "filings_with_body": 1,
        "indexed_without_body": 0,
        "annual_with_body": 1,
        "interim_with_body": 0,
        "trading_update_with_body": 0,
    }
    assert "IFX.DE" in BODY_GAP_BATCH_TICKERS
    assert _has_outstanding_ingest_gap(coverage, ticker="IFX.DE")
    assert not _has_outstanding_ingest_gap(coverage, ticker="MT.AS")


@patch("value_investor.research.filings.ensure_ir_allowlist_direct_filings_ingested")
@patch("value_investor.research.ingest_improvement.refetch_euro_filings_primary_bodies")
@patch("value_investor.research.ingest_improvement.fetch_filings_ir_allowlist")
def test_eng_20261228_02_cfr_sw_unmeasured_euro_ensure_before_primary(
    mock_ir_rows,
    mock_euro_primary,
    mock_ir_ensure,
    tmp_path: Path,
):
    """eng-20261228-02: zero-index CFR.SW must surface IR ensure attempted counts for igc compile."""
    mock_ir_rows.return_value = [
        {"id": "ir_a", "source": "ir_allowlist", "url": "https://www.richemont.com/a.pdf"},
        {"id": "ir_b", "source": "ir_allowlist", "url": "https://www.richemont.com/b.pdf"},
        {"id": "ir_c", "source": "ir_allowlist", "url": "https://www.richemont.com/c.pdf"},
    ]
    mock_ir_ensure.return_value = {
        "skipped": False,
        "merge": {"added": 3, "total_allowlist": 3},
        "attempted": 3,
        "fetched": 2,
        "ir_refetch": {"attempted": 3, "fetched": 2},
    }
    mock_euro_primary.return_value = {
        "attempted": 0,
        "fetched": 0,
        "with_body_before": 2,
        "with_body_after": 2,
        "residual": {"attempted": 0, "fetched": 0},
        "ir_allowlist": {"attempted": 0, "fetched": 0},
    }
    sources = tmp_path / "sources"
    filings = sources / "filings"
    filings.mkdir(parents=True)
    target = IngestImprovementTarget(
        ticker="CFR.SW",
        name="Compagnie Financière Richemont SA",
        signal="buy",
        filings_total=0,
        filings_with_body=0,
        indexed_without_body=0,
    )
    bundle = _run_improvement_primary_body_refetch(
        target=target,
        market="smi",
        sources_dir=sources,
        target_max_bodies=5,
        prune_failed_residual_fetches=False,
        inventory={"filings_summary": {"with_body": 0, "total": 0}},
        before=0,
    )
    mock_ir_ensure.assert_called_once()
    assert int(bundle["ir_refetch"].get("attempted") or 0) >= 3
    assert int(bundle["ir_refetch"].get("fetched") or 0) >= 2


def test_eng_20261203_02_ifx_de_thin_pack_primary_refetch_reports_ir_stats(
    mock_euro_primary,
    mock_ir_rows,
    tmp_path: Path,
):
    """eng-20261203-02: thin-pack IFX.DE must surface non-zero ir_refetch stats for gap-closure compile."""
    mock_ir_rows.return_value = [
        {"id": "ir_a", "source": "ir_allowlist", "url": "https://example.test/a.pdf"},
        {"id": "ir_b", "source": "ir_allowlist", "url": "https://example.test/b.pdf"},
        {"id": "ir_c", "source": "ir_allowlist", "url": "https://example.test/c.pdf"},
    ]
    mock_euro_primary.return_value = {
        "attempted": 2,
        "fetched": 2,
        "with_body_before": 1,
        "with_body_after": 3,
        "residual": {"attempted": 0, "fetched": 0},
        "ir_allowlist": {"attempted": 2, "fetched": 2, "with_body_after": 3},
    }
    sources = tmp_path / "sources"
    filings = sources / "filings"
    filings.mkdir(parents=True)
    (filings / "filings_index.json").write_text(
        json.dumps(
            {
                "summary": {"total": 1, "with_body": 1, "annual": 1, "interim": 0},
                "filings": [
                    {
                        "id": "ir_945c81dcbcf5056b",
                        "source": "ir_allowlist",
                        "period": "annual",
                        "has_body": True,
                        "url": "https://www.infineon.com/assets/row/public/documents/corporate/investors/annual-reports/2025/2025-annual-report-v01-00-en.pdf",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    target = IngestImprovementTarget(
        ticker="IFX.DE",
        name="Infineon Technologies AG",
        signal="buy",
        filings_total=1,
        filings_with_body=1,
        indexed_without_body=0,
    )
    bundle = _run_improvement_primary_body_refetch(
        target=target,
        market="euro_depth",
        sources_dir=sources,
        target_max_bodies=5,
        prune_failed_residual_fetches=True,
        inventory={"filings_summary": {"with_body": 1, "total": 1}},
        before=1,
    )
    assert int(bundle["ir_refetch"].get("attempted") or 0) >= 2
    assert int(bundle["ir_refetch"].get("fetched") or 0) >= 2


def test_committed_publish_dirs_honours_explicit_override(tmp_path: Path):
    from value_investor.research.ingest_improvement import _committed_publish_dirs

    data, dest = _committed_publish_dirs(
        tmp_path / "output",
        committed_data_dir=tmp_path / "override" / "data",
        committed_dest_dir=tmp_path / "override" / "docs",
    )
    assert data == tmp_path / "override" / "data"
    assert dest == tmp_path / "override" / "docs"


def test_committed_publish_dirs_scratch_when_output_not_under_docs(tmp_path: Path):
    from value_investor.research.ingest_improvement import _committed_publish_dirs

    data, dest = _committed_publish_dirs(
        tmp_path / "output",
        committed_data_dir=None,
        committed_dest_dir=None,
    )
    assert data == tmp_path / "committed_docs" / "data"
    assert dest == tmp_path / "committed_docs"
    assert (data / "latest.json").is_file()


def test_committed_publish_dirs_committed_when_output_under_docs(tmp_path: Path, monkeypatch):
    from value_investor.research.ingest_improvement import _committed_publish_dirs

    monkeypatch.chdir(tmp_path)
    docs_data = tmp_path / "docs" / "data"
    docs_data.mkdir(parents=True)

    data, dest = _committed_publish_dirs(
        Path("docs/data"),
        committed_data_dir=None,
        committed_dest_dir=None,
    )
    assert data == Path("docs/data")
    assert dest == Path("docs")

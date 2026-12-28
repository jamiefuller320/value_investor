"""Tests for research source ingestion helpers."""

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from value_investor.research.ingest import _strip_html, ingest_research_sources, merge_news_articles


def test_strip_html_removes_tags():
    assert _strip_html("<p>Hello <b>world</b></p>") == "Hello world"


def test_merge_news_articles_deduplicates_by_id():
    first = [{"id": "a", "title": "One", "published_at": "2026-07-01"}]
    second = [
        {"id": "a", "title": "One duplicate", "published_at": "2026-07-02"},
        {"id": "b", "title": "Two"},
    ]
    merged = merge_news_articles(first, second)
    assert len(merged) == 2
    assert {item["id"] for item in merged} == {"a", "b"}
    assert merged[0]["id"] == "a"
    assert merged[0]["title"] == "One duplicate"


@patch("value_investor.research.ingest.fetch_google_news_rss", return_value=[])
@patch("value_investor.research.ingest.fetch_yfinance_news", return_value=[])
@patch(
    "value_investor.research.ingest.fetch_annual_financials", return_value={"income_statement": {}}
)
@patch("value_investor.research.filings.ingest_filings")
@patch("value_investor.research.filings.refetch_ir_allowlist_filing_bodies")
@patch(
    "value_investor.research.filings.refetch_residual_filing_bodies", return_value={"fetched": 0}
)
def test_ingest_euro_updates_summary_when_ir_merge_adds_indexes(
    _mock_residual,
    mock_ir_refetch,
    mock_ingest_filings,
    _mock_financials,
    _mock_yf_news,
    _mock_google_news,
    tmp_path: Path,
):
    """Euro ingest must reflect IR allowlist merge even when body fetch returns 0."""
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir(parents=True)
    index_path = filings_dir / "filings_index.json"
    index_path.write_text(
        '{"summary": {"total": 2, "with_body": 0, "annual": 2}, '
        '"sources_used": ["ir_allowlist"], "filings": []}',
        encoding="utf-8",
    )
    mock_ingest_filings.return_value = {
        "filings_index_path": str(index_path),
        "filings_summary": {"total": 0, "with_body": 0, "annual": 0},
        "filings_sources": [],
    }
    mock_ir_refetch.return_value = {
        "fetched": 0,
        "merge": {"added": 2, "total_allowlist": 2},
    }

    meta = ingest_research_sources(
        ticker="AED.BR",
        company_name="Aedifica NV/SA",
        screening_snapshot={"ticker": "AED.BR", "name": "Aedifica NV/SA", "signal": "buy"},
        sources_dir=tmp_path,
        market="euro_depth",
        deepen_history=False,
    )

    assert int(meta["filings_summary"]["total"]) == 2
    assert meta["filings_sources"] == ["ir_allowlist"]


@patch("value_investor.research.ingest.fetch_google_news_rss", return_value=[])
@patch("value_investor.research.ingest.fetch_yfinance_news", return_value=[])
@patch(
    "value_investor.research.ingest.fetch_annual_financials", return_value={"income_statement": {}}
)
@patch("value_investor.research.filings.ingest_filings")
@patch("value_investor.research.filings.refetch_ir_allowlist_filing_bodies")
@patch(
    "value_investor.research.filings.refetch_residual_filing_bodies", return_value={"fetched": 0}
)
def test_ingest_tsx60_runs_ir_allowlist_refetch_like_euro(
    _mock_residual,
    mock_ir_refetch,
    mock_ingest_filings,
    _mock_financials,
    _mock_yf_news,
    _mock_google_news,
    tmp_path: Path,
):
    """eng-20260912-21: TSX ingest must merge/fetch builtin IR allowlist (SU.TO SEC exhibits)."""
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir(parents=True)
    index_path = filings_dir / "filings_index.json"
    index_path.write_text(
        '{"summary": {"total": 43, "with_body": 26, "annual": 5}, '
        '"sources_used": ["sec_edgar"], "filings": []}',
        encoding="utf-8",
    )
    mock_ingest_filings.return_value = {
        "filings_index_path": str(index_path),
        "filings_summary": {"total": 43, "with_body": 26, "annual": 5},
        "filings_sources": ["sec_edgar"],
    }

    def _ir_refetch_side_effect(filings_dir, ticker, **kwargs):
        index_path.write_text(
            '{"summary": {"total": 48, "with_body": 31, "annual": 5}, '
            '"sources_used": ["sec_edgar", "ir_allowlist"], "filings": []}',
            encoding="utf-8",
        )
        return {
            "fetched": 5,
            "merge": {"added": 5, "total_allowlist": 5},
        }

    mock_ir_refetch.side_effect = _ir_refetch_side_effect

    meta = ingest_research_sources(
        ticker="SU.TO",
        company_name="Suncor Energy Inc.",
        screening_snapshot={"ticker": "SU.TO", "name": "Suncor Energy Inc.", "signal": "buy"},
        sources_dir=tmp_path,
        market="tsx60",
        deepen_history=False,
    )

    mock_ir_refetch.assert_called_once()
    assert mock_ir_refetch.call_args.kwargs["ticker"] == "SU.TO"
    assert int(meta["filings_summary"]["with_body"]) == 31
    assert "ir_allowlist" in meta["filings_sources"]


@patch("value_investor.research.ingest.fetch_google_news_rss", return_value=[])
@patch("value_investor.research.ingest.fetch_yfinance_news", return_value=[])
@patch(
    "value_investor.research.ingest.fetch_annual_financials", return_value={"income_statement": {}}
)
@patch("value_investor.research.filings.ingest_filings")
@patch("value_investor.research.filings.extract_ir_presentation_metrics")
@patch("value_investor.research.filings.refetch_ir_presentation_sources")
@patch("value_investor.research.filings.fetch_filings_ir_allowlist")
def test_eng_20260921_02_uk_ingest_runs_ir_results_presentation_pipeline(
    mock_ir_rows,
    mock_ir_refetch,
    mock_extract_metrics,
    mock_ingest_filings,
    _mock_financials,
    _mock_yf_news,
    _mock_google_news,
    tmp_path: Path,
):
    """eng-20260921-02: FTSE IR allowlist tickers refetch decks and write ir_presentation_metrics."""
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir(parents=True)
    index_path = filings_dir / "filings_index.json"
    index_path.write_text(
        '{"summary": {"total": 5, "with_body": 2, "annual": 2}, '
        '"sources_used": ["investegate_direct"], "filings": []}',
        encoding="utf-8",
    )
    mock_ingest_filings.return_value = {
        "filings_index_path": str(index_path),
        "filings_summary": {"total": 5, "with_body": 2, "annual": 2},
        "filings_sources": ["investegate_direct"],
    }
    mock_ir_rows.return_value = [{"id": "ir_f5cc65dca4e5855a", "source": "ir_allowlist"}]
    mock_ir_refetch.return_value = {
        "fetched": 1,
        "merge": {"added": 1, "total_allowlist": 4},
        "with_body_after": 3,
        "ir_presentation_metrics": {
            "bridge_count": 2,
            "segment_split_count": 0,
            "lease_maturity_count": 0,
            "mandatory": True,
        },
    }

    meta = ingest_research_sources(
        ticker="FGP.L",
        company_name="FirstGroup plc",
        screening_snapshot={"ticker": "FGP.L", "name": "FirstGroup plc", "signal": "strong_buy"},
        sources_dir=tmp_path,
        market="ftse350",
        deepen_history=False,
    )

    mock_ir_refetch.assert_called_once()
    assert mock_ir_refetch.call_args.kwargs["ticker"] == "FGP.L"
    assert mock_ir_refetch.call_args.kwargs["sources_dir"] == tmp_path
    mock_extract_metrics.assert_not_called()
    metrics = meta["ir_presentation_metrics"]
    assert metrics["bridge_count"] == 2
    assert metrics["mandatory"] is True


@patch("value_investor.research.ingest.fetch_google_news_rss", return_value=[])
@patch("value_investor.research.ingest.fetch_yfinance_news", return_value=[])
@patch(
    "value_investor.research.ingest.fetch_annual_financials", return_value={"income_statement": {}}
)
@patch("value_investor.research.filings.ingest_filings")
@patch("value_investor.research.filings.refetch_ir_presentation_sources")
@patch("value_investor.research.filings.ensure_ir_allowlist_direct_filings_ingested")
@patch("value_investor.research.filings.ensure_hkex_direct_filings_ingested")
def test_asia_ingest_ensures_ir_allowlist_direct_for_c6l_si(
    mock_hkex_ensure,
    mock_ir_ensure,
    mock_ir_presentation,
    mock_ingest_filings,
    _mock_financials,
    _mock_yf_news,
    _mock_google_news,
    tmp_path: Path,
):
    """eng-20261116-01: sti deepen must bootstrap SGX allowlist before generic IR refetch."""
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir(parents=True)
    index_path = filings_dir / "filings_index.json"
    index_path.write_text(
        json.dumps(
            {
                "summary": {"total": 1, "with_body": 0, "annual": 0, "interim": 0},
                "filings": [],
            }
        ),
        encoding="utf-8",
    )
    mock_hkex_ensure.return_value = {"skipped": True, "reason": "not_hk_ticker"}
    mock_ingest_filings.return_value = {
        "filings_index_path": str(index_path),
        "filings_regime": "asia_filings",
        "filings_summary": {"total": 1, "with_body": 0},
        "filings_sources": ["google_news_asia"],
    }
    mock_ir_ensure.return_value = {
        "skipped": False,
        "merge": {"added": 3, "total_allowlist": 3},
        "attempted": 3,
        "fetched": 2,
        "ir_refetch": {"attempted": 3, "fetched": 2, "note": "refetch_ir_presentation_sources"},
    }
    mock_ir_presentation.return_value = {
        "attempted": 0,
        "fetched": 0,
        "note": "refetch_ir_presentation_sources",
    }

    meta = ingest_research_sources(
        ticker="C6L.SI",
        company_name="Singapore Airlines Limited",
        screening_snapshot={"ticker": "C6L.SI", "name": "Singapore Airlines", "signal": "buy"},
        sources_dir=tmp_path,
        market="sti",
        deepen_history=True,
    )

    mock_ir_ensure.assert_called_once()
    assert mock_ir_ensure.call_args.kwargs["ticker"] == "C6L.SI"
    assert meta["ir_refetch"]["fetched"] == 2
    assert meta["ir_refetch"]["attempted"] == 3


@patch("value_investor.research.ingest.fetch_google_news_rss", return_value=[])
@patch("value_investor.research.ingest.fetch_yfinance_news", return_value=[])
@patch(
    "value_investor.research.ingest.fetch_annual_financials", return_value={"income_statement": {}}
)
@patch("value_investor.research.filings.ingest_filings")
@patch("value_investor.research.filings.refetch_ir_allowlist_filing_bodies")
@patch("value_investor.research.filings.refetch_residual_filing_bodies")
@patch("value_investor.research.filings.ensure_ir_allowlist_direct_filings_ingested")
def test_euro_smi_ingest_ensures_ir_allowlist_direct_for_cfr_sw_eng_20261228_02(
    mock_ir_ensure,
    mock_residual,
    mock_ir_refetch,
    mock_ingest_filings,
    _mock_financials,
    _mock_yf_news,
    _mock_google_news,
    tmp_path: Path,
):
    """eng-20261228-02: unmeasured CFR.SW library pins bootstrap Richemont IR before residual refetch."""
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir(parents=True)
    mock_ingest_filings.return_value = {
        "filings_index_path": str(filings_dir / "filings_index.json"),
        "filings_regime": "euro_filings",
        "filings_summary": {"total": 0, "with_body": 0, "annual": 0, "interim": 0},
        "filings_sources": [],
    }
    mock_ir_ensure.return_value = {
        "skipped": False,
        "merge": {"added": 3, "total_allowlist": 3},
        "attempted": 3,
        "fetched": 2,
        "ir_refetch": {
            "attempted": 3,
            "fetched": 2,
            "merge": {"added": 3, "total_allowlist": 3},
            "note": "refetch_ir_presentation_sources",
        },
    }
    mock_residual.return_value = {
        "attempted": 0,
        "fetched": 0,
        "note": "no residual gaps",
    }
    mock_ir_refetch.return_value = {
        "attempted": 0,
        "fetched": 0,
        "note": "no missing IR allowlist bodies",
    }

    meta = ingest_research_sources(
        ticker="CFR.SW",
        company_name="Compagnie Financière Richemont SA",
        screening_snapshot={
            "ticker": "CFR.SW",
            "name": "Richemont",
            "signal": "buy",
        },
        sources_dir=tmp_path,
        market="smi",
        deepen_history=True,
    )

    mock_ir_ensure.assert_called_once()
    assert mock_ir_ensure.call_args.kwargs["ticker"] == "CFR.SW"
    assert meta["ir_refetch"]["attempted"] == 3
    assert meta["ir_refetch"]["fetched"] == 2


@patch("value_investor.research.ingest.fetch_google_news_rss", return_value=[])
@patch("value_investor.research.ingest.fetch_yfinance_news", return_value=[])
@patch(
    "value_investor.research.ingest.fetch_annual_financials", return_value={"income_statement": {}}
)
@patch("value_investor.research.filings.ingest_filings")
@patch("value_investor.research.filings.refetch_ir_presentation_sources")
@patch("value_investor.research.filings.fetch_filings_ir_allowlist")
def test_eng_20261110_03_uk_ingest_ir_presentation_for_megp_l(
    mock_ir_rows,
    mock_ir_refetch,
    mock_ingest_filings,
    _mock_financials,
    _mock_yf_news,
    _mock_google_news,
    tmp_path: Path,
):
    """eng-20261110-03: MEGP.L gap-fill/IR path uses refetch_ir_presentation_sources."""
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir(parents=True)
    mock_ingest_filings.return_value = {
        "filings_index_path": str(filings_dir / "filings_index.json"),
        "filings_summary": {"total": 3, "with_body": 1},
        "filings_sources": ["investegate_direct"],
    }
    (filings_dir / "filings_index.json").write_text(
        '{"summary": {"total": 3, "with_body": 1}, "filings": []}',
        encoding="utf-8",
    )
    mock_ir_rows.return_value = [{"id": "ir_megp_pres", "source": "ir_allowlist"}]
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

    meta = ingest_research_sources(
        ticker="MEGP.L",
        company_name="ME Group International plc",
        screening_snapshot={"ticker": "MEGP.L", "name": "ME Group", "signal": "strong_buy"},
        sources_dir=tmp_path,
        market="ftse350",
        deepen_history=False,
    )

    mock_ir_refetch.assert_called_once()
    assert meta["ir_presentation_metrics"]["segment_split_count"] == 1
    assert meta["ir_refetch"]["note"] == "refetch_ir_presentation_sources"


def test_attach_filing_interim_financials_when_yahoo_quarterlies_empty(tmp_path: Path):
    """eng-20260918-15: ITV-like empty Yahoo quarterlies get filing_interim_financials attachment."""
    import json

    from value_investor.research.ingest import attach_filing_interim_financials

    filings_dir = tmp_path / "filings"
    bodies_dir = filings_dir / "bodies"
    bodies_dir.mkdir(parents=True)
    body_path = bodies_dir / "h1.txt"
    body_path.write_text(
        "ITV plc Interim results for the six months ended 30 June 2026\n"
        "Adjusted EPS for the period was 2.2p (2025: 1.8p). "
        "with free cash flow of £40 million (30 June 2025: £43 million).",
        encoding="utf-8",
    )
    (filings_dir / "filings_index.json").write_text(
        json.dumps(
            {
                "filings": [
                    {
                        "id": "h1",
                        "headline": "ITV plc Interim Results to 30 June 2026",
                        "url": "https://example.com/half-year-report.pdf",
                        "period": "interim",
                        "has_body": True,
                        "body_path": str(body_path),
                        "published_at": "2026-07-31T00:00:00+00:00",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    financials = {
        "quarterly_income": {},
        "quarterly_cashflow": {},
    }
    merged = attach_filing_interim_financials(
        financials,
        filings_dir=filings_dir,
        ticker="ITV.L",
        sources_dir=tmp_path,
    )
    interim = merged.get("filing_interim_financials") or {}
    assert interim.get("interim_highlights", {}).get("free_cash_flow_millions") == 40.0
    assert (tmp_path / "filing_interim_financials.json").is_file()


@pytest.mark.committed_data
def test_research_index_cohesion_matches_committed_verdict_count_in_repo():
    """CI: committed verdict memos must appear in latest.json research[] (eng-20261025-05)."""
    from pathlib import Path

    from value_investor.research.ingest import research_index_cohesion_metrics

    metrics = research_index_cohesion_metrics(data_dir=Path("docs/data"))
    assert metrics["index_missing_committed_verdicts"] == 0
    assert metrics["counts_match"] is True
    assert metrics["committed_with_verdict"] == metrics["indexed_verdict_count"]
    assert metrics["committed_with_verdict"] > 0


@pytest.mark.committed_data
def test_research_overlay_cohesion_wires_in_universe_committed_verdicts_in_repo():
    """CI: every in-universe committed verdict must bind to latest.json reports[] (eng-20261028-04)."""
    from pathlib import Path

    from value_investor.research.ingest import (
        overlay_cohesion_ci_violations,
        research_overlay_cohesion_metrics,
    )

    metrics = research_overlay_cohesion_metrics(data_dir=Path("docs/data"))
    assert metrics["wired_missing_committed_verdicts_in_universe"] == 0
    assert metrics["report_verdict_drift_in_universe"] == []
    assert metrics["buy_tier_unwired_with_committed_verdict"] == []
    assert metrics["strong_buy_unwired_with_committed_verdict"] == []
    assert metrics["wired_missing_committed_verdicts_apply_layer"] == 0
    assert metrics["wired_missing_committed_verdicts_unreconciled"] == []
    assert overlay_cohesion_ci_violations(metrics) == []
    assert metrics["cohesive"] is True
    assert metrics["buy_tier_wired_count"] == metrics["buy_tier_count"]
    assert metrics["strong_buy_wired_count"] == metrics["strong_buy_count"]


@pytest.mark.committed_data
def test_research_publish_triangle_cohesive_in_repo():
    """eng-20261213-04: committed, research[] index, and reports[] overlay must agree."""
    from pathlib import Path

    from value_investor.research.ingest import research_publish_triangle_metrics

    metrics = research_publish_triangle_metrics(data_dir=Path("docs/data"))
    assert metrics["cohesive"] is True
    assert metrics["index_report_verdict_drift"] == []
    assert metrics["index"]["index_missing_committed_verdicts"] == 0
    assert metrics["overlay"]["wired_missing_committed_verdicts_in_universe"] == 0


def test_reconcile_committed_research_overlay_binds_report_verdict(tmp_path: Path):
    from value_investor.research.document import ResearchDocument
    from value_investor.research.ingest import (
        reconcile_committed_research_overlay,
        research_overlay_cohesion_metrics,
    )
    from value_investor.storage import write_json

    data_dir = tmp_path / "data"
    committed = data_dir / "research" / "ENQ.L"
    committed.mkdir(parents=True)
    write_json(
        committed / "research.json",
        ResearchDocument(
            ticker="ENQ.L",
            name="EnQuest PLC",
            signal="buy",
            version=1,
            created_at="2026-10-01T00:00:00+00:00",
            updated_at="2026-10-01T00:00:00+00:00",
            mode="initial",
            research_verdict="caution",
            research_risk_level="high",
            research_confidence=0.55,
            research_rationale="Leverage risk on H1 cash.",
        ).to_dict(),
        compact=True,
    )
    latest_path = data_dir / "latest.json"
    write_json(
        latest_path,
        {
            "reports": [
                {
                    "ticker": "ENQ.L",
                    "name": "EnQuest PLC",
                    "signal": "buy",
                    "models_passed": 6,
                    "model_count": 22,
                    "composite_score": 0.6,
                    "sector_composite_score": 0.55,
                    "families_passed": 3,
                    "data_quality_score": 0.9,
                    "metrics_present": 18,
                    "metrics_total": 20,
                    "weeks_at_signal": 2,
                    "signal_trend": "stable",
                    "conviction_score": 0.4,
                    "stability_label": "persistent",
                    "timing_signal": "neutral",
                    "timing_score": 0.0,
                    "action_note": "",
                    "summary": "Screen only",
                    "passed_models": [],
                    "key_metrics": {},
                }
            ],
            "research": [],
        },
        compact=True,
    )

    before = research_overlay_cohesion_metrics(
        data_dir=data_dir,
        latest_path=latest_path,
        committed_root=committed.parent,
    )
    assert before["wired_missing_committed_verdicts_in_universe"] == 1

    result = reconcile_committed_research_overlay(
        data_dir=data_dir,
        latest_path=latest_path,
        committed_root=committed.parent,
        output_dir=tmp_path / "output",
    )
    assert result["refreshed"] is True
    assert result["wired_missing_committed_verdicts_in_universe"] == 0

    from value_investor.storage import read_json

    report = read_json(latest_path)["reports"][0]
    assert report["research_verdict"] == "caution"
    assert report["adjusted_signal"] == "hold"


def test_reconcile_committed_research_index_refreshes_stub_without_verdict(tmp_path: Path):
    """eng-20261213-04: research[] row without verdict must merge committed metadata (MKS.L-style)."""
    from value_investor.research.ingest import (
        reconcile_committed_research_index,
        research_index_cohesion_metrics,
    )
    from value_investor.storage import read_json, write_json

    data_dir = tmp_path / "data"
    committed = data_dir / "research" / "MKS.L"
    committed.mkdir(parents=True)
    write_json(
        committed / "research.json",
        {
            "ticker": "MKS.L",
            "name": "Marks and Spencer Group plc",
            "research_verdict": "accumulate",
            "version": 2,
        },
        compact=True,
    )
    (committed / "research.md").write_text("# MKS\n", encoding="utf-8")
    latest_path = data_dir / "latest.json"
    write_json(
        latest_path,
        {
            "research": [
                {
                    "ticker": "MKS.L",
                    "name": "Marks and Spencer Group plc",
                    "version": 1,
                    "memo_path": "research/MKS.L.md",
                }
            ],
            "reports": [{"ticker": "MKS.L", "signal": "buy"}],
        },
        compact=True,
    )

    before = research_index_cohesion_metrics(
        data_dir=data_dir,
        latest_path=latest_path,
        committed_root=committed.parent,
    )
    assert "MKS.L" in before["committed_not_indexed"]

    result = reconcile_committed_research_index(
        data_dir=data_dir,
        dest_dir=tmp_path / "docs",
        latest_path=latest_path,
        committed_root=committed.parent,
    )
    assert result["reconciled"] == ["MKS.L"]
    entry = read_json(latest_path)["research"][0]
    assert entry["research_verdict"] == "accumulate"


def test_reconcile_committed_research_index_merges_bnzl_l_from_output_markdown(tmp_path: Path):
    """eng-20261210-05: Sunday BNZL memo staged under output/ must index when committed_not_indexed."""
    from value_investor.research.ingest import (
        reconcile_committed_research_index,
        research_index_cohesion_metrics,
    )
    from value_investor.storage import write_json

    data_dir = tmp_path / "data"
    output_dir = tmp_path / "output"
    committed = data_dir / "research" / "BNZL.L"
    committed.mkdir(parents=True)
    write_json(
        committed / "research.json",
        {
            "ticker": "BNZL.L",
            "name": "Bunzl plc",
            "research_verdict": "accumulate",
            "research_rationale": "H1 cash generation and leverage within target range.",
            "research_path": str(output_dir / "research" / "BNZL.L" / "research.md"),
            "version": 1,
        },
        compact=True,
    )
    staged_md = output_dir / "research" / "BNZL.L"
    staged_md.mkdir(parents=True)
    (staged_md / "research.md").write_text("# Bunzl plc memo\n", encoding="utf-8")
    latest_path = data_dir / "latest.json"
    write_json(
        latest_path,
        {
            "research": [],
            "reports": [
                {
                    "ticker": "BNZL.L",
                    "name": "Bunzl plc",
                    "signal": "buy",
                }
            ],
        },
        compact=True,
    )

    result = reconcile_committed_research_index(
        data_dir=data_dir,
        dest_dir=tmp_path / "docs",
        latest_path=latest_path,
        committed_root=committed.parent,
        output_dir=output_dir,
    )
    assert result["reconciled"] == ["BNZL.L"]
    after = research_index_cohesion_metrics(
        data_dir=data_dir,
        latest_path=latest_path,
        committed_root=committed.parent,
    )
    assert after["index_missing_committed_verdicts"] == 0
    assert (tmp_path / "docs" / "research" / "BNZL.L.md").is_file()


def test_reconcile_committed_research_index_merges_docs_l_from_output_markdown(tmp_path: Path):
    """eng-20261129-06: verdict in committed json before research.md lands — index from output/."""
    from value_investor.research.ingest import (
        reconcile_committed_research_index,
        research_index_cohesion_metrics,
    )
    from value_investor.storage import write_json

    data_dir = tmp_path / "data"
    output_dir = tmp_path / "output"
    committed = data_dir / "research" / "DOCS.L"
    committed.mkdir(parents=True)
    write_json(
        committed / "research.json",
        {
            "ticker": "DOCS.L",
            "name": "Dr. Martens plc",
            "research_verdict": "caution",
            "research_rationale": "H1 FY27 revenue decline and leverage.",
            "research_path": str(output_dir / "research" / "DOCS.L" / "research.md"),
            "version": 1,
        },
        compact=True,
    )
    staged_md = output_dir / "research" / "DOCS.L"
    staged_md.mkdir(parents=True)
    (staged_md / "research.md").write_text("# Dr. Martens plc memo\n", encoding="utf-8")
    latest_path = data_dir / "latest.json"
    write_json(
        latest_path,
        {
            "research": [],
            "reports": [{"ticker": "DOCS.L", "name": "Dr. Martens plc", "signal": "buy"}],
        },
        compact=True,
    )

    result = reconcile_committed_research_index(
        data_dir=data_dir,
        dest_dir=tmp_path / "docs",
        latest_path=latest_path,
        committed_root=committed.parent,
        output_dir=output_dir,
    )
    assert result["reconciled"] == ["DOCS.L"]
    after = research_index_cohesion_metrics(
        data_dir=data_dir,
        latest_path=latest_path,
        committed_root=committed.parent,
    )
    assert after["index_missing_committed_verdicts"] == 0
    assert (tmp_path / "docs" / "research" / "DOCS.L.md").is_file()


def test_reconcile_committed_research_index_merges_amc_l_structured_verdict(tmp_path: Path):
    """eng-20261220-05: first-time buy-tier AMC.L memo indexes from output/ research_path."""
    from value_investor.research.ingest import (
        reconcile_committed_research_index,
        reconcile_committed_research_overlay,
        research_index_cohesion_metrics,
        research_publish_triangle_metrics,
    )
    from value_investor.storage import write_json

    data_dir = tmp_path / "data"
    output_dir = tmp_path / "output"
    committed = data_dir / "research" / "AMC.L"
    committed.mkdir(parents=True)
    staged_md = output_dir / "research" / "AMC.L"
    staged_md.mkdir(parents=True)
    (staged_md / "research.md").write_text("# Airtel Mobile Commerce memo\n", encoding="utf-8")
    write_json(
        committed / "research.json",
        {
            "ticker": "AMC.L",
            "name": "Airtel Mobile Commerce N.V.",
            "mode": "structured_verdict",
            "research_verdict": "accumulate",
            "research_path": "output/research/AMC.L/research.md",
            "version": 1,
        },
        compact=True,
    )
    latest_path = data_dir / "latest.json"
    write_json(
        latest_path,
        {
            "research": [],
            "reports": [
                {
                    "ticker": "AMC.L",
                    "name": "Airtel Mobile Commerce N.V.",
                    "signal": "buy",
                }
            ],
        },
        compact=True,
    )

    index_result = reconcile_committed_research_index(
        data_dir=data_dir,
        dest_dir=tmp_path / "docs",
        latest_path=latest_path,
        committed_root=committed.parent,
        output_dir=output_dir,
    )
    assert index_result["reconciled"] == ["AMC.L"]
    index_after = research_index_cohesion_metrics(
        data_dir=data_dir,
        latest_path=latest_path,
        committed_root=committed.parent,
    )
    assert index_after["index_missing_committed_verdicts"] == 0
    assert index_after["research_index_count"] == index_after["committed_with_verdict"]

    overlay_result = reconcile_committed_research_overlay(
        data_dir=data_dir,
        latest_path=latest_path,
        committed_root=committed.parent,
        output_dir=output_dir,
    )
    assert overlay_result["wired_missing_committed_verdicts_in_universe"] == 0

    triangle = research_publish_triangle_metrics(
        data_dir=data_dir,
        latest_path=latest_path,
        committed_root=committed.parent,
    )
    assert triangle["cohesive"] is True


def test_reconcile_committed_research_index_merges_enq_l(tmp_path: Path):
    from value_investor.research.ingest import (
        reconcile_committed_research_index,
        research_index_cohesion_metrics,
    )
    from value_investor.storage import write_json

    data_dir = tmp_path / "data"
    committed = data_dir / "research" / "ENQ.L"
    committed.mkdir(parents=True)
    write_json(
        committed / "research.json",
        {
            "ticker": "ENQ.L",
            "name": "EnQuest PLC",
            "research_verdict": "caution",
            "research_rationale": "Adjusted H1 cash generation with leverage risk.",
            "version": 1,
        },
        compact=True,
    )
    (committed / "research.md").write_text("# EnQuest PLC memo\n", encoding="utf-8")
    latest_path = data_dir / "latest.json"
    write_json(latest_path, {"research": [], "reports": []}, compact=True)

    result = reconcile_committed_research_index(
        data_dir=data_dir,
        dest_dir=tmp_path / "docs",
        latest_path=latest_path,
        committed_root=committed.parent,
    )
    assert result["reconciled"] == ["ENQ.L"]
    after = research_index_cohesion_metrics(
        data_dir=data_dir,
        latest_path=latest_path,
        committed_root=committed.parent,
    )
    assert after["index_missing_committed_verdicts"] == 0
    assert (tmp_path / "docs" / "research" / "ENQ.L.md").is_file()


def test_research_overlay_cohesion_wired_missing_excludes_off_universe(tmp_path: Path):
    """Unindexed off-universe memos still count until merged onto research[] overlay index."""
    from value_investor.research.ingest import research_overlay_cohesion_metrics
    from value_investor.storage import write_json

    data_dir = tmp_path / "data"
    committed = data_dir / "research"
    write_json(
        committed / "PINE.L" / "research.json",
        {
            "ticker": "PINE.L",
            "name": "Pinewood Technologies Group PLC",
            "research_verdict": "neutral",
            "version": 1,
        },
        compact=True,
    )
    write_json(
        committed / "ENQ.L" / "research.json",
        {
            "ticker": "ENQ.L",
            "name": "EnQuest PLC",
            "research_verdict": "caution",
            "version": 1,
        },
        compact=True,
    )
    latest_path = data_dir / "latest.json"
    write_json(
        latest_path,
        {
            "research": [],
            "reports": [
                {
                    "ticker": "ENQ.L",
                    "name": "EnQuest PLC",
                    "signal": "buy",
                    "models_passed": 6,
                    "model_count": 22,
                    "composite_score": 0.6,
                    "sector_composite_score": 0.55,
                    "families_passed": 3,
                    "data_quality_score": 0.9,
                    "metrics_present": 18,
                    "metrics_total": 20,
                    "weeks_at_signal": 2,
                    "signal_trend": "stable",
                    "conviction_score": 0.4,
                    "stability_label": "persistent",
                    "timing_signal": "neutral",
                    "timing_score": 0.0,
                    "action_note": "",
                    "summary": "Screen only",
                    "passed_models": [],
                    "key_metrics": {},
                }
            ],
        },
        compact=True,
    )

    metrics = research_overlay_cohesion_metrics(
        data_dir=data_dir,
        latest_path=latest_path,
        committed_root=committed,
    )
    assert metrics["off_universe_committed_count"] == 1
    assert metrics["wired_missing_committed_verdicts_in_universe"] == 1
    assert metrics["wired_missing_committed_verdicts"] == 2
    assert metrics["wired_missing_committed_verdicts_on_reports"] == 2


def test_wired_missing_committed_verdicts_reconciled_on_overlay_index(tmp_path: Path):
    """eng-20261222-04: off-universe PINE/VTY-style memos on research[] must not flag apply-layer gaps."""
    from value_investor.research.ingest import research_overlay_cohesion_metrics
    from value_investor.storage import write_json

    data_dir = tmp_path / "data"
    committed = data_dir / "research"
    for ticker, verdict in (("PINE.L", "neutral"), ("VTY.L", "caution")):
        write_json(
            committed / ticker / "research.json",
            {"ticker": ticker, "research_verdict": verdict, "version": 1},
            compact=True,
        )
    latest_path = data_dir / "latest.json"
    write_json(
        latest_path,
        {
            "research": [
                {"ticker": "PINE.L", "research_verdict": "neutral"},
                {"ticker": "VTY.L", "research_verdict": "caution"},
            ],
            "reports": [
                {
                    "ticker": "ENQ.L",
                    "name": "EnQuest PLC",
                    "signal": "buy",
                }
            ],
        },
        compact=True,
    )
    write_json(
        committed / "ENQ.L" / "research.json",
        {"ticker": "ENQ.L", "research_verdict": "caution", "version": 1},
        compact=True,
    )

    metrics = research_overlay_cohesion_metrics(
        data_dir=data_dir,
        latest_path=latest_path,
        committed_root=committed,
    )
    assert metrics["committed_overlay_index_reconciled"] == ["PINE.L", "VTY.L"]
    assert metrics["wired_missing_committed_verdicts_on_reports"] == 3
    assert metrics["wired_missing_committed_verdicts_apply_layer"] == 1
    assert metrics["wired_missing_committed_verdicts"] == 1
    assert metrics["wired_missing_committed_verdicts_in_universe"] == 1


@pytest.mark.committed_data
def test_research_overlay_cohesion_apply_layer_wired_missing_reconciled_in_repo():
    """CI: PINE.L and VTY.L are off-universe but published on research[] — apply gap must be 0."""
    from pathlib import Path

    from value_investor.research.ingest import research_overlay_cohesion_metrics

    metrics = research_overlay_cohesion_metrics(data_dir=Path("docs/data"))
    assert metrics["wired_missing_committed_verdicts_apply_layer"] == 0
    assert set(metrics["committed_overlay_index_reconciled"]) >= {"PINE.L", "VTY.L"}
    assert metrics["wired_missing_committed_verdicts_on_reports"] == 2
    trace = {row["ticker"]: row for row in metrics["committed_overlay_publish_trace"]}
    assert trace["PINE.L"]["publish_path"] == "research_index_overlay"
    assert trace["PINE.L"]["apply_layer_reconciled"] is True
    assert trace["VTY.L"]["publish_path"] == "research_index_overlay"
    assert trace["VTY.L"]["apply_layer_reconciled"] is True


@pytest.mark.committed_data
def test_eng_20261227_02_overlay_cohesion_ci_violations_clean_in_repo():
    """eng-20261227-02: buy-tier / strong_buy committed rows must wire through publish reconcile."""
    from pathlib import Path

    from value_investor.research.ingest import (
        overlay_cohesion_ci_violations,
        research_overlay_cohesion_metrics,
    )

    metrics = research_overlay_cohesion_metrics(data_dir=Path("docs/data"))
    assert overlay_cohesion_ci_violations(metrics) == []


def test_trace_committed_overlay_publish_flags_buy_tier_unwired(tmp_path: Path):
    """eng-20261227-02: in-universe buy-tier gaps trace to reports overlay refresh."""
    from value_investor.research.ingest import (
        load_committed_overlay_publish_inputs,
        overlay_cohesion_ci_violations,
        research_overlay_cohesion_metrics,
        trace_committed_overlay_publish_gaps,
    )
    from value_investor.storage import write_json

    data_dir = tmp_path / "data"
    committed = data_dir / "research" / "RKT.L"
    committed.mkdir(parents=True)
    write_json(
        committed / "research.json",
        {"ticker": "RKT.L", "research_verdict": "caution", "version": 1},
        compact=True,
    )
    latest_path = data_dir / "latest.json"
    write_json(
        latest_path,
        {
            "research": [],
            "reports": [
                {"ticker": "RKT.L", "name": "Reckitt", "signal": "strong_buy"},
            ],
        },
        compact=True,
    )
    loaded = load_committed_overlay_publish_inputs(
        data_dir=data_dir,
        latest_path=latest_path,
        committed_root=committed.parent,
    )
    trace = trace_committed_overlay_publish_gaps(
        reports=loaded["reports"],
        index_rows=loaded["index_rows"],
        verdict_tickers=loaded["verdict_tickers"],
        wired_tickers=loaded["wired_tickers"],
        report_tickers=loaded["report_tickers"],
        committed_verdicts=loaded["committed_verdicts"],
    )
    assert trace[0]["ticker"] == "RKT.L"
    assert trace[0]["publish_path"] == "reports_overlay"
    assert trace[0]["reconcile"] == "reconcile_committed_research_overlay"

    metrics = research_overlay_cohesion_metrics(
        data_dir=data_dir,
        latest_path=latest_path,
        committed_root=committed.parent,
    )
    assert metrics["strong_buy_unwired_with_committed_verdict"] == ["RKT.L"]
    violations = overlay_cohesion_ci_violations(metrics)
    assert any("strong_buy RKT.L" in row for row in violations)


def test_reconcile_committed_overlay_index_merges_off_universe_missing_index(tmp_path: Path):
    """eng-20261222-04: off-universe committed memo must land on research[] via overlay reconcile."""
    from value_investor.research.ingest import (
        reconcile_committed_overlay_index,
        research_overlay_cohesion_metrics,
    )
    from value_investor.storage import read_json, write_json

    data_dir = tmp_path / "data"
    committed = data_dir / "research" / "PINE.L"
    committed.mkdir(parents=True)
    write_json(
        committed / "research.json",
        {
            "ticker": "PINE.L",
            "name": "Pinewood",
            "research_verdict": "neutral",
            "version": 1,
        },
        compact=True,
    )
    (committed / "research.md").write_text("# Pine\n", encoding="utf-8")
    latest_path = data_dir / "latest.json"
    write_json(latest_path, {"research": [], "reports": []}, compact=True)

    before = research_overlay_cohesion_metrics(
        data_dir=data_dir,
        latest_path=latest_path,
        committed_root=committed.parent,
    )
    assert before["wired_missing_committed_verdicts_apply_layer"] == 1

    result = reconcile_committed_overlay_index(
        data_dir=data_dir,
        dest_dir=tmp_path / "docs",
        latest_path=latest_path,
        committed_root=committed.parent,
    )
    assert result["reconciled"] == ["PINE.L"]
    assert result["wired_missing_committed_verdicts_apply_layer"] == 0
    entry = read_json(latest_path)["research"][0]
    assert entry["research_verdict"] == "neutral"


def test_reconcile_committed_research_publish_indexes_all_missing_verdicts(tmp_path: Path):
    """eng-20261107-04: scoped tickers must not skip index merge for off-batch memos (HBR.L-style)."""
    from value_investor.research.ingest import reconcile_committed_research_publish
    from value_investor.storage import write_json

    data_dir = tmp_path / "data"
    committed = data_dir / "research"
    for ticker in ("ENQ.L", "HBR.L"):
        tree = committed / ticker
        tree.mkdir(parents=True)
        write_json(
            tree / "research.json",
            {
                "ticker": ticker,
                "name": ticker,
                "research_verdict": "neutral",
                "version": 1,
            },
            compact=True,
        )
        (tree / "research.md").write_text(f"# {ticker}\n", encoding="utf-8")
    latest_path = data_dir / "latest.json"
    write_json(latest_path, {"research": [], "reports": []}, compact=True)

    scoped = reconcile_committed_research_publish(
        data_dir=data_dir,
        dest_dir=tmp_path / "docs",
        latest_path=latest_path,
        committed_root=committed,
        output_dir=tmp_path / "output",
        tickers=["ENQ.L"],
    )
    assert scoped["index"]["reconciled"] == ["ENQ.L"]

    write_json(latest_path, {"research": [], "reports": []}, compact=True)
    full = reconcile_committed_research_publish(
        data_dir=data_dir,
        dest_dir=tmp_path / "docs",
        latest_path=latest_path,
        committed_root=committed,
        output_dir=tmp_path / "output",
    )
    assert set(full["index"]["reconciled"]) == {"ENQ.L", "HBR.L"}
    assert full["index"]["index_missing_committed_verdicts"] == 0


@patch("value_investor.research.overlay_refresh.refresh_dashboard_bundle", return_value=1)
def test_reconcile_committed_research_overlay_refreshes_stale_report_verdict(
    mock_refresh, tmp_path: Path
):
    """eng-20261213-04: wired overlay with wrong verdict must trigger dashboard refresh."""
    from value_investor.research.ingest import reconcile_committed_research_overlay
    from value_investor.storage import write_json

    data_dir = tmp_path / "data"
    committed = data_dir / "research"
    write_json(
        committed / "MKS.L" / "research.json",
        {"ticker": "MKS.L", "research_verdict": "accumulate", "version": 2},
        compact=True,
    )
    latest_path = data_dir / "latest.json"
    write_json(
        latest_path,
        {
            "research": [],
            "reports": [
                {
                    "ticker": "MKS.L",
                    "signal": "buy",
                    "research_verdict": "neutral",
                    "adjusted_signal": "hold",
                }
            ],
        },
        compact=True,
    )

    result = reconcile_committed_research_overlay(
        data_dir=data_dir,
        latest_path=latest_path,
        committed_root=committed,
        output_dir=tmp_path / "output",
    )
    assert result["refreshed"] is True
    assert result["overlay_targets"] == ["MKS.L"]
    mock_refresh.assert_called_once()


@patch("value_investor.research.overlay_refresh.refresh_dashboard_bundle", return_value=1)
def test_reconcile_committed_research_publish_refreshes_overlay_without_index_scope(
    mock_refresh, tmp_path: Path
):
    """Ingest-improvement index scope must not block full overlay reconcile (eng-20261101-04)."""
    from value_investor.research.ingest import reconcile_committed_research_publish
    from value_investor.storage import write_json

    data_dir = tmp_path / "data"
    committed = data_dir / "research"
    for ticker, verdict in (("ENQ.L", "caution"), ("OTHER.L", "accumulate")):
        write_json(
            committed / ticker / "research.json",
            {"ticker": ticker, "research_verdict": verdict, "version": 1},
            compact=True,
        )
    latest_path = data_dir / "latest.json"
    write_json(
        latest_path,
        {
            "research": [],
            "reports": [
                {"ticker": "ENQ.L", "signal": "buy"},
                {"ticker": "OTHER.L", "signal": "buy"},
            ],
        },
        compact=True,
    )

    result = reconcile_committed_research_publish(
        data_dir=data_dir,
        dest_dir=tmp_path / "docs",
        latest_path=latest_path,
        committed_root=committed,
        output_dir=tmp_path / "output",
        tickers=["ENQ.L"],
    )

    assert mock_refresh.call_count == 1
    assert result["overlay"]["refreshed"] is True
    assert set(result["overlay"]["overlay_targets"]) == {"ENQ.L", "OTHER.L"}


@patch("value_investor.research.ingest.fetch_google_news_rss", return_value=[])
@patch("value_investor.research.ingest.fetch_yfinance_news", return_value=[])
@patch(
    "value_investor.research.ingest.fetch_annual_financials", return_value={"income_statement": {}}
)
@patch(
    "value_investor.research.gap_fill_sources.deepen_thin_filings_if_needed",
    return_value={"skipped": True},
)
@patch("value_investor.research.filings.refetch_uk_primary_filing_bodies")
@patch("value_investor.research.filings.refresh_uk_filing_listings_into_index")
@patch("value_investor.research.filings.ingest_filings")
def test_uk_deepen_ingest_refreshes_listings_before_body_refetch_enq_l(
    mock_ingest_filings,
    mock_refresh,
    mock_uk_refetch,
    _mock_deepen,
    _mock_financials,
    _mock_yf_news,
    _mock_google_news,
    tmp_path: Path,
):
    """ENQ.L-style UK memo ingest should merge fresh listings then refetch bodies."""
    mock_ingest_filings.return_value = {
        "filings_index_path": str(tmp_path / "filings" / "filings_index.json"),
        "filings_summary": {"total": 3, "with_body": 0, "annual": 2, "interim": 1},
        "filings_sources": ["companies_house"],
        "filings_regime": "uk_rns",
    }
    mock_refresh.return_value = {"added": 2, "added_interim": 1}
    mock_uk_refetch.return_value = {"fetched": 2, "with_body_after": 2}

    meta = ingest_research_sources(
        ticker="ENQ.L",
        company_name="EnQuest PLC",
        screening_snapshot={"ticker": "ENQ.L", "signal": "buy"},
        sources_dir=tmp_path,
        market="ftse_smallcap",
        deepen_history=True,
    )

    assert mock_refresh.call_count >= 1
    assert mock_refresh.call_args.kwargs.get("max_ch_accounts") == 5
    mock_uk_refetch.assert_called_once()
    assert meta["filings_summary"]["total"] >= 3


@patch("value_investor.research.ingest.fetch_google_news_rss", return_value=[])
@patch("value_investor.research.ingest.fetch_yfinance_news", return_value=[])
@patch(
    "value_investor.research.ingest.fetch_annual_financials", return_value={"income_statement": {}}
)
@patch(
    "value_investor.research.gap_fill_sources.deepen_thin_filings_if_needed",
    return_value={"skipped": True},
)
@patch("value_investor.research.filings.refetch_uk_primary_filing_bodies")
@patch("value_investor.research.filings.refresh_uk_filing_listings_into_index")
@patch("value_investor.research.filings.ingest_filings")
def test_uk_deepen_refetches_when_statutory_interim_listing_missing(
    mock_ingest_filings,
    mock_refresh,
    mock_uk_refetch,
    _mock_deepen,
    _mock_financials,
    _mock_yf_news,
    _mock_google_news,
    tmp_path: Path,
):
    """eng-20261101-04: bodied FY without H1 row must trigger UK primary refetch."""
    mock_ingest_filings.return_value = {
        "filings_index_path": str(tmp_path / "filings" / "filings_index.json"),
        "filings_summary": {"total": 1, "annual": 1, "interim": 0, "with_body": 1},
        "filings_sources": ["companies_house"],
        "filings_regime": "uk_rns",
    }
    mock_refresh.return_value = {"added": 0, "added_interim": 0}
    mock_uk_refetch.return_value = {"fetched": 1, "with_body_after": 2}

    ingest_research_sources(
        ticker="KGF.L",
        company_name="Kingfisher plc",
        screening_snapshot={"ticker": "KGF.L", "signal": "buy"},
        sources_dir=tmp_path,
        market="ftse350",
        deepen_history=True,
    )

    mock_uk_refetch.assert_called_once()

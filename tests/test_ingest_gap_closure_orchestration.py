"""Tests for ingest gap-closure orchestration hooks."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

from value_investor.ingest_gap_closure import (
    SECTOR_HEADWIND_GATE_COVERAGE_GAP_SIGNATURE,
    data_self_heal_sector_headwind_gap_closure_rerun,
    evaluate_eng_idle_gap_closure_dispatch,
    evaluate_weekly_gap_closure_followup,
    paper_holding_tickers,
    sector_headwind_coverage_gap_priority_tickers,
    select_library_gap_closure_candidate,
)
from value_investor.storage import write_json
from value_investor.summary import CompanyReport


def _gap_data_dir(tmp_path: Path, ticker: str = "HLN.L") -> Path:
    data_dir = tmp_path / "docs" / "data"
    filings = data_dir / "research" / ticker / "sources" / "filings"
    filings.mkdir(parents=True)
    (filings / "filings_index.json").write_text(
        json.dumps(
            {
                "summary": {"total": 2, "annual": 1, "interim": 1, "with_body": 1},
                "filings": [
                    {"period": "annual", "has_body": True},
                    {"period": "interim", "has_body": False},
                ],
            }
        ),
        encoding="utf-8",
    )
    latest = data_dir / "latest.json"
    latest.write_text(
        json.dumps(
            {
                "reports": [
                    {
                        "ticker": ticker,
                        "name": "Test Co",
                        "sector": "Health",
                        "signal": "strong_buy",
                        "models_passed": 5,
                        "model_count": 10,
                        "composite_score": 0.8,
                        "sector_composite_score": 0.8,
                        "families_passed": 4,
                        "passed_families": "cheapness,quality",
                        "data_quality_score": 0.9,
                        "metrics_present": 18,
                        "metrics_total": 20,
                        "weeks_at_signal": 1,
                        "signal_trend": "new",
                        "conviction_score": 0.5,
                        "stability_label": "new",
                        "timing_signal": "neutral",
                        "timing_score": 0.0,
                        "rsi_14": 50.0,
                        "price_vs_sma200_pct": 0.0,
                        "action_note": "",
                        "summary": "test",
                        "passed_models": [],
                        "key_metrics": {},
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    return data_dir


def test_weekly_gap_closure_followup_dispatches_when_gaps_remain(tmp_path: Path):
    data_dir = _gap_data_dir(tmp_path)
    result = evaluate_weekly_gap_closure_followup(
        health_after={"indexed_without_body": 3, "zero_body_buy_tier": 0},
        was_gap_closure_run=False,
        latest_path=data_dir / "latest.json",
        data_dir=data_dir,
        tasks_path=data_dir / "engineering_tasks.json",
        runs_path=data_dir / "ingest_gap_closure_runs.json",
    )
    assert result["should_dispatch"] is True
    assert result["trigger"] == "weekly_followup"
    assert result["pin_ticker"] == "HLN.L"


def test_eng_idle_gap_closure_prefers_paper_holdings(tmp_path: Path):
    data_dir = _gap_data_dir(tmp_path, ticker="HLN.L")
    paper_dir = data_dir / "paper_automation" / "ai_judgment"
    paper_dir.mkdir(parents=True)
    (paper_dir / "automated_fund.json").write_text(
        json.dumps({"holdings": {"HLN.L": {"shares": 10}}}),
        encoding="utf-8",
    )
    assert "HLN.L" in paper_holding_tickers(data_dir)
    result = evaluate_eng_idle_gap_closure_dispatch(
        open_count=0,
        pr_open_count=0,
        latest_path=data_dir / "latest.json",
        data_dir=data_dir,
        tasks_path=data_dir / "engineering_tasks.json",
        runs_path=data_dir / "ingest_gap_closure_runs.json",
    )
    assert result["should_dispatch"] is True
    assert result["trigger"] == "eng_idle"
    assert result["pin_ticker"] == "HLN.L"


def test_eng_idle_skips_when_queue_not_idle(tmp_path: Path):
    data_dir = _gap_data_dir(tmp_path)
    result = evaluate_eng_idle_gap_closure_dispatch(
        open_count=2,
        pr_open_count=0,
        latest_path=data_dir / "latest.json",
        data_dir=data_dir,
    )
    assert result["should_dispatch"] is False
    assert result["reason"] == "engineering queue not idle"


def test_weekly_followup_ignores_recent_library_intensive(tmp_path: Path):
    data_dir = _gap_data_dir(tmp_path)
    runs_path = data_dir / "ingest_gap_closure_runs.json"
    write_json(
        runs_path,
        {
            "runs": [
                {
                    "id": "igc-euro",
                    "recorded_at": datetime.now(UTC).isoformat(),
                    "params": {
                        "intensive_gap_closure": True,
                        "market_id": "euro_depth",
                        "universe": "library",
                    },
                }
            ]
        },
        compact=False,
    )
    result = evaluate_weekly_gap_closure_followup(
        health_after={"indexed_without_body": 3, "zero_body_buy_tier": 0},
        was_gap_closure_run=False,
        latest_path=data_dir / "latest.json",
        data_dir=data_dir,
        tasks_path=data_dir / "engineering_tasks.json",
        runs_path=runs_path,
    )
    assert result["should_dispatch"] is True
    assert result["pin_ticker"] == "HLN.L"


def _library_report(ticker: str) -> CompanyReport:
    return CompanyReport(
        ticker=ticker,
        name=ticker,
        sector="X",
        signal="buy",
        models_passed=5,
        model_count=10,
        composite_score=0.6,
        sector_composite_score=0.55,
        families_passed=3,
        passed_families="cheapness",
        data_quality_score=0.8,
        metrics_present=10,
        metrics_total=12,
        weeks_at_signal=1,
        signal_trend="stable",
        conviction_score=0.5,
        stability_label="stable",
        timing_signal="hold",
        timing_score=0.0,
        rsi_14=None,
        price_vs_sma200_pct=None,
        action_note="",
        trade_plan=None,
        summary="",
        passed_models=[],
        key_metrics={},
    )


def test_sector_headwind_coverage_gap_priority_tickers_decline_first(tmp_path: Path):
    gate = tmp_path / "sector_headwind_gate.json"
    gate.write_text(
        json.dumps(
            {
                "sectors": {
                    "cac40:Energy": {
                        "market": "cac40",
                        "verdict": "insufficient_data",
                        "buy_tier_members": ["TTE.PA"],
                        "reasons": [{"code": "TOO_FEW_SECTOR_MEMBERS"}],
                    },
                    "cac40:Healthcare": {
                        "market": "cac40",
                        "verdict": "insufficient_data",
                        "buy_tier_members": ["SAN.PA"],
                        "reasons": [{"code": "OPERATING_DECLINE_STORE_THIN_FALLBACK"}],
                    },
                }
            }
        ),
        encoding="utf-8",
    )
    ordered = sector_headwind_coverage_gap_priority_tickers(
        "cac40",
        gate_store_path=gate,
    )
    assert ordered == ["SAN.PA", "TTE.PA"]


def test_select_library_gap_closure_prefers_sector_headwind_decline_pin(tmp_path: Path):
    root = tmp_path / "library"
    market = "cac40"
    for ticker in ("SAN.PA", "TTE.PA"):
        filings = root / "markets" / market / "screen" / "research" / ticker / "sources" / "filings"
        filings.mkdir(parents=True)
        (filings / "filings_index.json").write_text(
            json.dumps(
                {
                    "summary": {"total": 2, "with_body": 0},
                    "filings": [{"period": "annual", "has_body": False}],
                }
            ),
            encoding="utf-8",
        )
    gate = tmp_path / "gate.json"
    gate.write_text(
        json.dumps(
            {
                "sectors": {
                    "cac40:Healthcare": {
                        "market": "cac40",
                        "verdict": "insufficient_data",
                        "buy_tier_members": ["SAN.PA"],
                        "reasons": [{"code": "INSUFFICIENT_CORE_COVERAGE"}],
                    },
                    "cac40:Energy": {
                        "market": "cac40",
                        "verdict": "insufficient_data",
                        "buy_tier_members": ["TTE.PA"],
                        "reasons": [{"code": "TOO_FEW_SECTOR_MEMBERS"}],
                    },
                }
            }
        ),
        encoding="utf-8",
    )
    reports = [_library_report("TTE.PA"), _library_report("SAN.PA")]
    with patch(
        "value_investor.ingest_gap_closure.sector_headwind_coverage_gap_priority_tickers",
        return_value=["SAN.PA", "TTE.PA"],
    ):
        result = select_library_gap_closure_candidate(
            market_id=market,
            library_root=root,
            reports=reports,
            coverage_gap_priority_tickers=["SAN.PA", "TTE.PA"],
        )
    assert result["should_dispatch"] is True
    assert result["pin_ticker"] == "SAN.PA"


def test_data_self_heal_sector_headwind_gap_closure_rerun_dispatch(tmp_path: Path):
    task = {
        "id": "eng-20261219-07",
        "evidence": {"signature": SECTOR_HEADWIND_GATE_COVERAGE_GAP_SIGNATURE},
    }
    with patch(
        "value_investor.ingest_gap_closure.evaluate_sector_headwind_coverage_gap_closure_batch",
        return_value={
            "should_dispatch": True,
            "pin_ticker": "SAN.PA",
            "market_id": "cac40",
        },
    ):
        result = data_self_heal_sector_headwind_gap_closure_rerun(task)
    assert result["should_dispatch"] is True
    assert result["pin_ticker"] == "SAN.PA"
    assert result["market_id"] == "cac40"
    assert result["rerun_library_ingest_loop"] is True
    assert result["rerun_workflow"] == "euro-ingest-loop.yml"

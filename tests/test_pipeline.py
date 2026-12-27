"""Tests for screening pipeline snapshot export behaviour."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd
import pytest

import value_investor.pipeline  # noqa: F401 — installs research snapshot hooks
from value_investor.models.classic import FCFYieldModel
from value_investor.models.graham_enterprising import GrahamEnterprisingModel
from value_investor.models.risk import EarningsQualityModel
from value_investor.research.document import ResearchDocument
from value_investor.research.overlay import apply_research_overlay
from value_investor.research.store import ResearchStore
from value_investor.scoring import evaluate_universe
from value_investor.scoring.cash_conversion_overlay import (
    enrich_signals_with_cash_conversion_overlay,
)
from value_investor.scoring.conviction_timing_overlay import (
    build_conviction_timing_overlay,
    enrich_signals_with_conviction_timing_overlay,
    resolve_transition_key,
)
from value_investor.scoring.dividend_sustainability_overlay import (
    enrich_signals_with_dividend_dual_fcf_research_prompts,
)
from value_investor.scoring.dividend_yield_overlay import enrich_signals_with_dividend_yield_overlay
from value_investor.scoring.earnings_basis_overlay import enrich_signals_with_earnings_basis_overlay
from value_investor.scoring.earnings_growth_overlay import (
    enrich_signals_with_earnings_growth_overlay,
)
from value_investor.scoring.fcf import (
    enrich_universe_with_canonical_fcf,
    enrich_universe_with_filing_metrics,
    extract_cashflow_metrics_from_annual_financials,
    fcf_filing_screen_mismatch,
    fcf_within_company_tolerance,
    fcf_yield_pass_suppressed,
    parse_adjusted_eps_growth_pct,
    parse_interim_eps_decline_pct,
    parse_screen_ttm_from_action_note,
    reconcile_fcf,
    reconcile_fcf_for_ticker,
    screen_ttm_from_row,
    suppress_fcf_yield_passes,
    suppress_high_dividend_yield_passes,
)
from value_investor.scoring.fcf_basis_overlay import (
    enrich_signals_with_fcf_basis_overlay,
    enrich_signals_with_run_history_fcf_action_notes,
    honour_fcf_action_notes_on_signals,
)
from value_investor.scoring.fcf_three_way_conviction_overlay import (
    enrich_signals_with_fcf_three_way_conviction_overlay,
)
from value_investor.scoring.healthcare_overlay import enrich_signals_with_healthcare_overlay
from value_investor.scoring.interim_quality_overlay import (
    enrich_signals_with_interim_quality_overlay,
)
from value_investor.scoring.leverage_overlay import (
    enrich_universe_with_leverage_override,
    leverage_override_triggered,
    parse_adjusted_net_debt_gbp,
)
from value_investor.scoring.quality_family_avoid_gate_overlay import (
    build_quality_family_avoid_gate_overlay,
    enrich_signals_with_quality_family_avoid_gate,
)
from value_investor.scoring.sector_cyclical_overlay_registry import (
    HOOK_AGRICULTURE_COMMODITIES_PLANTATION,
    HOOK_HEALTHCARE_NEGATIVE_FCF_LOW_PIOTROSKI,
    HOOK_UK_CONTRACTOR_BACKLOG_MARGIN,
    build_sector_cyclical_overlay_registry,
    enrich_signals_with_sector_cyclical_overlay_registry,
)
from value_investor.scoring.sector_overrides import (
    AGRICULTURE_COMMODITIES_SECTOR,
    TICKER_SECTOR_OVERRIDES,
    apply_sector_overrides,
    classification_source_sector_for_row,
    resolve_scoring_sector,
)
from value_investor.scoring.snapshot import (
    enforce_fcf_basis_in_snapshot,
    refresh_snapshot_from_document,
    sync_research_verdict_snapshots,
    write_screening_snapshot,
)
from value_investor.sector_scoring import add_sector_scores
from value_investor.storage import write_json
from value_investor.summary import (
    CompanyReport,
    build_company_reports,
    honour_fcf_action_note_enforcement,
)

pytestmark = pytest.mark.usefixtures("board_not_written")


def _minimal_report(**overrides) -> CompanyReport:
    base = dict(
        ticker="FGP.L",
        name="FirstGroup plc",
        sector="Industrials",
        signal="strong_buy",
        models_passed=11,
        model_count=22,
        composite_score=0.9,
        sector_composite_score=0.85,
        families_passed=5,
        passed_families="cheapness,quality,dividend,garp,risk",
        data_quality_score=1.0,
        metrics_present=20,
        metrics_total=20,
        weeks_at_signal=1,
        signal_trend="new",
        conviction_score=0.5,
        stability_label="new",
        timing_signal="neutral",
        timing_score=0.5,
        rsi_14=50.0,
        price_vs_sma200_pct=0.0,
        action_note="",
        trade_plan=None,
        summary="test",
        passed_models=["FCF Yield"],
        key_metrics={"P/E": "9.1"},
        failed_models=["Financial Health"],
        model_failures={"Financial Health": ["weak liquidity"]},
        screening_inputs={
            "debt_to_equity": 140.0,
            "current_ratio": 0.73,
            "earnings_growth_pct": -0.072,
            "ncav_available": False,
            "dividend_yield_raw": 0.04,
        },
    )
    base.update(overrides)
    return CompanyReport(**base)


def test_screening_snapshot_written_with_failed_models_and_piotroski(tmp_path: Path):
    signals = pd.DataFrame(
        [
            {
                "ticker": "GFTU.L",
                "name": "Grafton Group plc",
                "sector": "Industrials",
                "signal": "strong_buy",
                "models_passed": 11,
                "model_count": 22,
                "composite_score": 0.84,
                "sector_composite_score": 0.8,
                "families_passed": 5,
                "passed_families": "cheapness,quality,dividend,garp,risk",
                "data_quality_score": 1.0,
                "metrics_present": 20,
                "metrics_total": 20,
                "weeks_at_signal": 1,
                "signal_trend": "new",
                "conviction_score": 0.51,
                "stability_label": "new",
                "timing_signal": "neutral",
                "timing_score": 0.5,
                "rsi_14": 63.0,
                "price_vs_sma200_pct": 0.0,
                "timing_reasons": "[]",
                "action_note": "",
            }
        ]
    )
    model_results = pd.DataFrame(
        [
            {
                "ticker": "GFTU.L",
                "model_id": "buffett_quality",
                "model_name": "Buffett Quality",
                "passed": False,
                "score": 0.2,
                "reasons": "[]",
                "failed_criteria": "['ROE below threshold']",
            },
            {
                "ticker": "GFTU.L",
                "model_id": "piotroski_f",
                "model_name": "Piotroski F-Score",
                "passed": True,
                "score": 8 / 9,
                "reasons": "['F-Score=8/9', 'positive net income', 'positive operating cash flow']",
                "failed_criteria": "['asset turnover improving']",
            },
        ]
    )

    snapshot = build_company_reports(signals, model_results)[0].to_dict()
    snapshot_path = tmp_path / "screening_snapshot.json"
    write_json(snapshot_path, snapshot, compact=True, compress=False)

    written = json.loads(snapshot_path.read_text(encoding="utf-8"))
    assert "Buffett Quality" in written["failed_models"]
    assert written["model_failures"]["Buffett Quality"] == ["ROE below threshold"]
    assert written["piotroski_f_score"]["score"] == 8
    assert written["piotroski_f_score"]["passed"] is True
    assert written["signal"] == "strong_buy"


def test_refresh_snapshot_from_document_merges_research_verdict(tmp_path: Path):
    sources_dir = tmp_path / "research" / "FGP.L" / "sources"
    sources_dir.mkdir(parents=True)
    write_json(
        sources_dir / "screening_snapshot.json",
        {"ticker": "FGP.L", "signal": "strong_buy", "research_verdict": None},
        compact=True,
    )
    doc = ResearchDocument(
        ticker="FGP.L",
        name="FirstGroup plc",
        signal="strong_buy",
        version=2,
        created_at="2026-07-26T00:00:00+00:00",
        updated_at="2026-07-26T00:00:00+00:00",
        mode="gap_fill",
        research_verdict="caution",
        research_risk_level="medium",
        research_confidence=0.62,
        research_rationale="Leverage flags confirmed.",
        research_path=str(tmp_path / "research" / "FGP.L" / "research.md"),
    )

    assert refresh_snapshot_from_document(tmp_path, doc) is True
    written = json.loads((sources_dir / "screening_snapshot.json").read_text(encoding="utf-8"))
    assert written["research_verdict"] == "caution"
    assert written["research_risk_level"] == "medium"
    assert written["research_confidence"] == 0.62
    assert written["adjusted_signal"] == "buy"


def test_sync_research_verdict_snapshots_writes_full_report(tmp_path: Path):
    report = _minimal_report()
    doc = ResearchDocument(
        ticker="FGP.L",
        name="FirstGroup plc",
        signal="strong_buy",
        version=2,
        created_at="2026-07-26T00:00:00+00:00",
        updated_at="2026-07-26T00:00:00+00:00",
        mode="gap_fill",
        research_verdict="accumulate",
        research_risk_level="low",
        research_confidence=0.7,
        research_path=str(tmp_path / "research" / "FGP.L" / "research.md"),
    )

    updated = sync_research_verdict_snapshots(tmp_path, [report], [doc])
    assert updated == 1

    snapshot_path = tmp_path / "research" / "FGP.L" / "sources" / "screening_snapshot.json"
    written = json.loads(snapshot_path.read_text(encoding="utf-8"))
    assert written["screening_inputs"]["debt_to_equity"] == 140.0
    assert written["model_failures"]["Financial Health"] == ["weak liquidity"]
    assert written["research_verdict"] == "accumulate"
    assert written["adjusted_signal"] == "strong_buy"


def test_refresh_snapshot_honours_fcf_action_note_when_overlay_false(tmp_path: Path):
    """HLN.L-style: stale overlay=false must not leave buy beside FCF mismatch note."""
    sources_dir = tmp_path / "research" / "HLN.L" / "sources"
    sources_dir.mkdir(parents=True)
    write_json(
        sources_dir / "screening_snapshot.json",
        {
            "ticker": "HLN.L",
            "signal": "buy",
            "adjusted_signal": "buy",
            "fcf_basis_overlay": False,
            "conviction_score": 0.8022,
            "action_note": (
                "Buy — neutral timing | FCF basis mismatch: filing £2221M | screen TTM £1801.8M"
            ),
        },
        compact=True,
    )
    doc = ResearchDocument(
        ticker="HLN.L",
        name="Haleon plc",
        signal="buy",
        version=2,
        created_at="2026-09-04T00:00:00+00:00",
        updated_at="2026-09-04T00:00:00+00:00",
        mode="gap_fill",
        research_verdict="accumulate",
        research_risk_level="medium",
        research_confidence=0.7,
        research_rationale="Measured accumulation.",
        research_path=str(tmp_path / "research" / "HLN.L" / "research.md"),
    )

    assert refresh_snapshot_from_document(tmp_path, doc) is True
    written = json.loads((sources_dir / "screening_snapshot.json").read_text(encoding="utf-8"))
    assert written["fcf_basis_overlay"] is True
    assert written["fcf_basis_bound"] is True
    assert written["adjusted_signal"] == "hold"
    assert written["conviction_score"] == pytest.approx(0.8022 * 0.85)


def test_guard_screening_snapshot_export_attaches_fcf_basis_registry(tmp_path: Path):
    from value_investor.scoring.screening_export_guard import guard_screening_snapshot_export

    sources = tmp_path / "research" / "FGP.L" / "sources"
    filings = sources / "filings" / "bodies"
    filings.mkdir(parents=True)
    (sources / "financials_annual.json").write_text(
        json.dumps(
            {
                "ticker": "FGP.L",
                "cash_flow": {
                    "2026": {
                        "Operating Cash Flow": 615_600_000.0,
                        "Capital Expenditure": -253_000_000.0,
                        "Free Cash Flow": 362_600_000.0,
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    (sources / "fcf_bridge.json").write_text(
        json.dumps(
            {
                "ticker": "FGP.L",
                "fiscal_year": "2026",
                "currency": "GBP",
                "resolved": True,
                "policy_basis": "company_adjusted",
                "policy_fcf": 113_500_000.0,
                "company_adjusted": 113_500_000.0,
            }
        ),
        encoding="utf-8",
    )
    rns_body = filings / "fy2026_results.txt"
    rns_body.write_text(
        "Free cash flow of £73.8m before acquisitions and returns",
        encoding="utf-8",
    )
    (sources / "filings" / "filings_index.json").write_text(
        json.dumps(
            {
                "filings": [
                    {
                        "period": "annual",
                        "published_at": "2026-06-18T08:00:00Z",
                        "has_body": True,
                        "body_path": str(rns_body),
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    snapshot = {
        "ticker": "FGP.L",
        "signal": "strong_buy",
        "adjusted_signal": "buy",
        "conviction_score": 0.5,
        "fcf_basis_overlay": True,
        "free_cashflow": 362_600_000.0,
        "free_cashflow_screen_ttm": 302_812_512.0,
        "action_note": (
            "Buy — neutral timing | FCF basis mismatch: filing £362.6M | "
            "screen TTM £302.8M | company-adj £73.8M"
        ),
    }
    guarded = guard_screening_snapshot_export(snapshot, output_dir=tmp_path)
    fcf = guarded["fcf"]
    # Committed bridge policy_fcf wins over live RNS company-adj refresh (£73.8m).
    assert fcf["fcf_basis_registry"]["selected_fcf"] == pytest.approx(113_500_000.0)
    assert fcf["canonical"] == pytest.approx(113_500_000.0)
    assert fcf["fcf_basis_registry"]["selected_basis"] == "company_adjusted"
    assert guarded["fcf_basis_bound"] is True


def test_statutory_fcf_moat_leverage_overlay_caps_buy_despite_research_accumulate():
    """HIK.L-style thin statutory cover + moat leverage fail must not keep buy-tier adjusted signal."""
    from value_investor.scoring.snapshot import merge_research_verdict_into_snapshot

    snapshot = {
        "ticker": "HIK.L",
        "signal": "buy",
        "adjusted_signal": "buy",
        "conviction_score": 0.82,
        "fcf_dividend_coverage_net": 0.72,
        "model_failures": {"Economic Moat": ["leverage too high"]},
    }
    merged = merge_research_verdict_into_snapshot(
        snapshot,
        research_verdict="accumulate",
    )
    assert merged["research_verdict"] == "accumulate"
    assert merged["statutory_fcf_moat_leverage_overlay"] is True
    assert merged["adjusted_signal"] == "hold"
    assert merged["conviction_score"] == pytest.approx(0.82 * 0.85)


def test_cap_research_verdict_at_accumulate_coerces_buy_slug():
    from value_investor.scoring.fcf import cap_research_verdict_at_accumulate

    assert cap_research_verdict_at_accumulate("buy") == "accumulate"
    assert cap_research_verdict_at_accumulate("confirm") == "accumulate"
    assert cap_research_verdict_at_accumulate("caution") == "caution"


def test_cap_research_verdict_at_accumulate_is_a_ceiling_over_full_vocabulary():
    from value_investor.research.verdict import VERDICT_LABELS
    from value_investor.scoring.fcf import cap_research_verdict_at_accumulate
    from value_investor.scoring.snapshot import merge_research_verdict_into_snapshot

    assert set(VERDICT_LABELS) == {"accumulate", "neutral", "caution", "pass"}
    for verdict in VERDICT_LABELS:
        assert cap_research_verdict_at_accumulate(verdict) == verdict
    expected = {
        "buy": "accumulate",
        "confirm": "accumulate",
        "confirmed": "accumulate",
        "strong_buy": "accumulate",
        "Strong Buy": "accumulate",
        "StrongBuy": "accumulate",
        "hold": "neutral",
        "watch": "neutral",
        "watchlist": "neutral",
        "warn": "caution",
        "avoid": "pass",
        "reject": "pass",
        "skip": "pass",
        "Verdict: neutral\nRisk: medium": "neutral",
    }
    for raw, capped in expected.items():
        assert cap_research_verdict_at_accumulate(raw) == capped, raw
    assert cap_research_verdict_at_accumulate(None) is None
    assert cap_research_verdict_at_accumulate("") is None
    merged = merge_research_verdict_into_snapshot(
        {"ticker": "VSVS.L", "signal": "hold"}, research_verdict="neutral"
    )
    assert merged["research_verdict"] == "neutral"


def test_enforce_fcf_basis_caps_buy_research_verdict_when_moat_leverage_overlay():
    """Export re-enforcement must coerce buy-tier verdict slugs when overlay applies."""
    from value_investor.scoring.snapshot import enforce_fcf_basis_in_snapshot

    snapshot = {
        "ticker": "HIK.L",
        "signal": "buy",
        "adjusted_signal": "buy",
        "research_verdict": "buy",
        "conviction_score": 0.82,
        "fcf_dividend_coverage_net": 0.72,
        "model_failures": {"Economic Moat": ["leverage too high"]},
    }
    enforced = enforce_fcf_basis_in_snapshot(snapshot)
    assert enforced["research_verdict"] == "accumulate"
    assert enforced["statutory_fcf_moat_leverage_overlay"] is True
    assert enforced["adjusted_signal"] == "hold"


def test_sync_research_verdict_preserves_fcf_overlay_cap_for_hln_style_report(tmp_path: Path):
    report = honour_fcf_action_note_enforcement(
        _minimal_report(
            ticker="HLN.L",
            name="Haleon plc",
            signal="buy",
            fcf_basis_overlay=False,
            adjusted_signal="buy",
            conviction_score=0.8022,
            action_note=(
                "Buy — neutral timing | FCF basis mismatch: filing £2221M | screen TTM £1801.8M"
            ),
        )
    )
    doc = ResearchDocument(
        ticker="HLN.L",
        name="Haleon plc",
        signal="buy",
        version=2,
        created_at="2026-09-04T00:00:00+00:00",
        updated_at="2026-09-04T00:00:00+00:00",
        mode="gap_fill",
        research_verdict="accumulate",
        research_risk_level="medium",
        research_confidence=0.7,
        research_path=str(tmp_path / "research" / "HLN.L" / "research.md"),
    )

    sync_research_verdict_snapshots(tmp_path, [report], [doc])
    written = json.loads(
        (tmp_path / "research" / "HLN.L" / "sources" / "screening_snapshot.json").read_text(
            encoding="utf-8"
        )
    )
    assert written["fcf_basis_overlay"] is True
    assert written["adjusted_signal"] == "hold"


def test_publish_load_reports_enforces_mony_style_fcf_note(tmp_path: Path):
    """Dashboard publish must cap stale email_reports rows with FCF mismatch notes."""
    from value_investor.publish import _load_reports
    from value_investor.storage import write_json

    write_json(
        tmp_path / "email_reports.json",
        [
            {
                "ticker": "MONY.L",
                "name": "MONY Group plc",
                "signal": "strong_buy",
                "adjusted_signal": "strong_buy",
                "fcf_basis_overlay": False,
                "conviction_score": 0.5388,
                "action_note": (
                    "Strong Buy — neutral timing | FCF basis mismatch: filing £98.1M | "
                    "screen TTM £80M"
                ),
                "models_passed": 15,
                "model_count": 22,
                "composite_score": 0.7072,
                "families_passed": 5,
                "data_quality_score": 1.0,
                "metrics_present": 20,
                "metrics_total": 20,
                "weeks_at_signal": 2,
                "signal_trend": "stable",
                "stability_label": "building",
                "timing_signal": "neutral",
                "timing_score": 0.5,
                "summary": "Strong Buy (15/22 models).",
                "passed_models": [],
                "key_metrics": {},
            }
        ],
        compact=True,
    )

    reports, _run_at = _load_reports(tmp_path)
    mony = next(row for row in reports if row["ticker"] == "MONY.L")
    assert mony["fcf_basis_overlay"] is True
    assert mony["adjusted_signal"] == "buy"
    assert mony["conviction_score"] == pytest.approx(0.5388 * 0.85)


def test_publish_cli_import_succeeds_after_circular_import():
    """publish must load even when it pulls summary in before _load_reports exists."""
    import sys

    for module_name in (
        "value_investor.publish",
        "value_investor.publish_cli",
        "value_investor.summary",
    ):
        sys.modules.pop(module_name, None)

    import value_investor.publish_cli  # noqa: F401
    from value_investor.summary import ensure_fcf_export_hooks

    ensure_fcf_export_hooks()

    import value_investor.publish as publish_mod

    assert getattr(publish_mod, "_fcf_export_hooks_installed", False) is True
    assert publish_mod._load_reports.__name__ == "_load_reports_with_fcf_enforcement"


def test_build_dashboard_bundle_enforces_sbry_style_stale_email_reports(tmp_path: Path):
    """Stale email_reports rows must not ship buy beside an FCF mismatch note."""
    from value_investor.publish import build_dashboard_bundle
    from value_investor.storage import write_json

    write_json(
        tmp_path / "email_reports.json",
        [
            {
                "ticker": "SBRY.L",
                "name": "J Sainsbury plc",
                "signal": "buy",
                "adjusted_signal": "buy",
                "fcf_basis_overlay": False,
                "conviction_score": 0.5231,
                "action_note": (
                    "Buy — neutral timing | FCF basis mismatch: filing £923M | "
                    "screen TTM £821.9M | company-adj £574M | Research: Accumulate, Medium risk"
                ),
                "models_passed": 7,
                "model_count": 22,
                "composite_score": 0.5,
                "families_passed": 4,
                "data_quality_score": 1.0,
                "metrics_present": 20,
                "metrics_total": 20,
                "weeks_at_signal": 1,
                "signal_trend": "stable",
                "stability_label": "building",
                "timing_signal": "neutral",
                "timing_score": 0.5,
                "summary": "Buy (7/22 models).",
                "passed_models": [],
                "key_metrics": {},
            }
        ],
        compact=True,
    )
    signals = pd.DataFrame(
        [
            {
                "ticker": "SBRY.L",
                "run_at": "2026-09-06T06:47:53.947778+00:00",
            }
        ]
    )
    signals.to_csv(tmp_path / "latest_signals.csv", index=False)

    bundle = build_dashboard_bundle(tmp_path)
    sbry = next(row for row in bundle["reports"] if row["ticker"] == "SBRY.L")
    assert sbry["fcf_basis_overlay"] is True
    assert sbry["adjusted_signal"] == "hold"
    assert sbry["conviction_score"] == pytest.approx(0.5231 * 0.85)


def test_load_reports_enforces_srp_style_stale_email_reports_immediately(tmp_path: Path):
    """Publish must enforce FCF notes on cached rows without waiting for deferred hooks."""
    import sys

    for module_name in (
        "value_investor.publish",
        "value_investor.publish_cli",
        "value_investor.summary",
    ):
        sys.modules.pop(module_name, None)

    from value_investor.publish import _load_reports
    from value_investor.storage import write_json

    write_json(
        tmp_path / "email_reports.json",
        [
            {
                "ticker": "SRP.L",
                "name": "Serco Group plc",
                "signal": "buy",
                "adjusted_signal": "buy",
                "fcf_basis_overlay": False,
                "conviction_score": 0.557915,
                "action_note": (
                    "Buy — neutral timing | FCF basis mismatch: filing £413.5M | "
                    "screen TTM £361.2M | company-adj £219M"
                ),
                "models_passed": 4,
                "model_count": 22,
                "composite_score": 0.6179,
                "families_passed": 4,
                "data_quality_score": 1.0,
                "metrics_present": 20,
                "metrics_total": 20,
                "weeks_at_signal": 9,
                "signal_trend": "stable",
                "stability_label": "persistent",
                "timing_signal": "neutral",
                "timing_score": 0.5,
                "summary": "Buy (4/22 models).",
                "passed_models": [],
                "key_metrics": {},
            }
        ],
        compact=True,
    )

    reports, _run_at = _load_reports(tmp_path)
    srp = next(row for row in reports if row["ticker"] == "SRP.L")
    assert srp["fcf_basis_overlay"] is True
    assert srp["adjusted_signal"] == "hold"
    assert srp["conviction_score"] == pytest.approx(0.557915 * 0.85)


def test_enrich_signals_with_fcf_basis_overlay_honours_srp_style_buy(tmp_path: Path):
    """Pipeline export must cap buy -> hold when company-adj FCF diverges (SRP.L-style)."""
    sources = tmp_path / "research" / "SRP.L" / "sources"
    filings = sources / "filings" / "bodies"
    filings.mkdir(parents=True)
    (sources / "financials_annual.json").write_text(
        json.dumps(
            {
                "ticker": "SRP.L",
                "cash_flow": {
                    "2025": {
                        "Operating Cash Flow": 500_000_000.0,
                        "Capital Expenditure": -86_500_000.0,
                        "Free Cash Flow": 413_500_000.0,
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    (filings / "annual_results.txt").write_text(
        "Company-adjusted free cash flow of £219.0m after lease adjustments",
        encoding="utf-8",
    )
    (sources / "filings" / "filings_index.json").write_text(
        json.dumps(
            {
                "filings": [
                    {
                        "period": "annual",
                        "has_body": True,
                        "body_path": str(filings / "annual_results.txt"),
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    signals = pd.DataFrame(
        [
            {
                "ticker": "SRP.L",
                "signal": "buy",
                "conviction_score": 0.557915,
                "free_cashflow": 413_500_000.0,
                "free_cashflow_screen_ttm": 361_200_000.0,
                "action_note": (
                    "Buy — neutral timing | FCF basis mismatch: filing £413.5M | "
                    "screen TTM £361.2M | company-adj £219M"
                ),
            }
        ]
    )
    model_results = pd.DataFrame(
        [
            {
                "ticker": "SRP.L",
                "model_id": "fcf_yield",
                "model_name": "FCF Yield",
                "passed": True,
                "score": 0.8,
                "reasons": "[]",
                "failed_criteria": "[]",
            }
        ]
    )

    enriched = enrich_signals_with_fcf_basis_overlay(signals, model_results, output_dir=tmp_path)

    assert bool(enriched.iloc[0]["fcf_basis_overlay"]) is True
    assert enriched.iloc[0]["adjusted_signal"] == "hold"
    assert enriched.iloc[0]["conviction_score"] == pytest.approx(0.557915 * 0.85)


def test_apply_research_overlay_syncs_screening_snapshot(tmp_path: Path):
    report = _minimal_report()
    doc = ResearchDocument(
        ticker="FGP.L",
        name="FirstGroup plc",
        signal="strong_buy",
        version=2,
        created_at="2026-07-26T00:00:00+00:00",
        updated_at="2026-07-26T00:00:00+00:00",
        mode="gap_fill",
        research_verdict="caution",
        research_risk_level="medium",
        research_confidence=0.62,
        research_path=str(tmp_path / "research" / "FGP.L" / "research.md"),
    )

    updated = apply_research_overlay([report], [doc])
    assert updated[0].research_verdict == "caution"

    snapshot_path = tmp_path / "research" / "FGP.L" / "sources" / "screening_snapshot.json"
    written = json.loads(snapshot_path.read_text(encoding="utf-8"))
    assert written["research_verdict"] == "caution"
    assert written["screening_inputs"]["current_ratio"] == 0.73


def test_research_store_save_refreshes_screening_snapshot(tmp_path: Path):
    sources_dir = tmp_path / "research" / "FGP.L" / "sources"
    sources_dir.mkdir(parents=True)
    write_json(
        sources_dir / "screening_snapshot.json",
        {"ticker": "FGP.L", "signal": "strong_buy"},
        compact=True,
    )
    store = ResearchStore(tmp_path)
    doc = ResearchDocument(
        ticker="FGP.L",
        name="FirstGroup plc",
        signal="strong_buy",
        version=1,
        created_at="2026-07-26T00:00:00+00:00",
        updated_at="2026-07-26T00:00:00+00:00",
        mode="gap_fill",
        research_verdict="pass",
        research_confidence=0.5,
    )
    store.save(doc)

    written = json.loads((sources_dir / "screening_snapshot.json").read_text(encoding="utf-8"))
    assert written["research_verdict"] == "pass"
    assert written["adjusted_signal"] == "hold"


def test_prepare_gap_fill_attaches_peer_model_pass_table(tmp_path: Path, monkeypatch):
    from unittest.mock import patch

    from value_investor.research.gap_fill_sources import prepare_gap_fill_source_pack

    history_dir = tmp_path / "history"
    history_dir.mkdir()
    monkeypatch.setattr(
        "value_investor.research.gap_fill_sources.COMMITTED_HISTORY_DIR",
        history_dir,
    )
    monkeypatch.setattr("value_investor.storage.COMMITTED_HISTORY_DIR", history_dir)
    run_at = "2026-09-02T10:22:48.084715+00:00"
    write_json(
        history_dir / "run_20260902_102248.json.gz",
        {
            "run_at": run_at,
            "signals": [
                {
                    "ticker": "MEGP.L",
                    "signal": "strong_buy",
                    "adjusted_signal": "buy",
                    "sector": "Industrials",
                    "models_passed": 15.0,
                },
                {
                    "ticker": "FGP.L",
                    "signal": "strong_buy",
                    "adjusted_signal": "strong_buy",
                    "sector": "Industrials",
                    "models_passed": 14.0,
                },
            ],
        },
        compress=True,
    )
    write_json(
        history_dir / "models_20260902_102248.json.gz",
        {
            "run_at": run_at,
            "models": [
                {
                    "ticker": "MEGP.L",
                    "model_id": "economic_moat",
                    "passed": True,
                    "score": 0.9,
                },
                {
                    "ticker": "FGP.L",
                    "model_id": "economic_moat",
                    "passed": False,
                    "score": 0.2,
                },
            ],
        },
        compress=True,
    )

    output_dir = tmp_path / "output"
    sources_dir = output_dir / "research" / "MEGP.L" / "sources"
    sources_dir.mkdir(parents=True)
    write_json(
        sources_dir / "screening_snapshot.json",
        {"ticker": "MEGP.L", "signal": "strong_buy", "sector": "Industrials"},
        compact=True,
    )
    filings_dir = sources_dir / "filings"
    filings_dir.mkdir(parents=True)
    (filings_dir / "filings_index.json").write_text(
        json.dumps({"summary": {"with_body": 0}, "filings": []}),
        encoding="utf-8",
    )

    with (
        patch(
            "value_investor.research.gap_fill_sources.refetch_missing_filing_bodies",
            return_value={"fetched": 0, "with_body_after": 0},
        ),
        patch(
            "value_investor.research.gap_fill_sources.refetch_uk_primary_filing_bodies",
            return_value={
                "fetched": 0,
                "companies_house": {},
                "rns": {"investegate": {}, "ticker_rns": {}},
            },
        ),
        patch(
            "value_investor.research.gap_fill_sources.fetch_filings_ir_allowlist",
            return_value=[],
        ),
        patch(
            "value_investor.research.gap_fill_sources.refetch_ir_allowlist_filing_bodies",
            return_value={"fetched": 0, "with_body_after": 0},
        ),
        patch(
            "value_investor.research.gap_fill_sources.fetch_alternate_gap_fill_news",
            return_value=[],
        ),
    ):
        pack = prepare_gap_fill_source_pack(
            ticker="MEGP.L",
            company_name="ME Group International plc",
            sources_dir=sources_dir,
            open_questions=["widest moat in group"],
            market="ftse350",
        )

    table_path = sources_dir / "peer_model_pass_table.json"
    assert table_path.exists()
    table = json.loads(table_path.read_text(encoding="utf-8"))
    assert table["peer_count"] == 2
    moat_row = next(row for row in table["model_rows"] if row["model_id"] == "economic_moat")
    assert moat_row["peer_passes"]["MEGP.L"] is True
    assert moat_row["peer_passes"]["FGP.L"] is False
    assert moat_row["peer_scores"]["MEGP.L"] == pytest.approx(0.9)
    assert pack["peer_model_pass_table"]["attached"] is True
    assert (output_dir / "research" / "FGP.L" / "sources" / "screen_run_manifest.json").exists()

    snapshot = json.loads((sources_dir / "screening_snapshot.json").read_text(encoding="utf-8"))
    assert snapshot["peer_model_pass_table"]["peer_count"] == 2


def _consumer_defensive_universe_with_plantation() -> pd.DataFrame:
    """Plantation misclassified as Consumer Defensive: cheap vs FMCG, not vs full universe."""
    return pd.DataFrame(
        [
            {
                "ticker": "AEP.L",
                "name": "AEP Plantations Plc",
                "sector": "Consumer Defensive",
                "trailing_pe": 10.0,
                "price_to_book": 1.5,
                "dividend_yield": 0.056,
                "free_cashflow": 80,
                "market_cap": 1000,
                "enterprise_value": 950,
                "ebitda": 120,
                "return_on_equity": 0.15,
            },
            {
                "ticker": "ULVR.L",
                "name": "Unilever PLC",
                "sector": "Consumer Defensive",
                "trailing_pe": 22.0,
                "price_to_book": 5.0,
                "dividend_yield": 0.03,
                "free_cashflow": 40,
                "market_cap": 1000,
                "enterprise_value": 1100,
                "ebitda": 80,
                "return_on_equity": 0.12,
            },
            {
                "ticker": "DGE.L",
                "name": "Diageo plc",
                "sector": "Consumer Defensive",
                "trailing_pe": 25.0,
                "price_to_book": 6.0,
                "dividend_yield": 0.025,
                "free_cashflow": 30,
                "market_cap": 1000,
                "enterprise_value": 1150,
                "ebitda": 70,
                "return_on_equity": 0.10,
            },
            {
                "ticker": "ABF.L",
                "name": "Associated British Foods",
                "sector": "Consumer Defensive",
                "trailing_pe": 28.0,
                "price_to_book": 4.5,
                "dividend_yield": 0.02,
                "free_cashflow": 25,
                "market_cap": 1000,
                "enterprise_value": 1200,
                "ebitda": 65,
                "return_on_equity": 0.09,
            },
            {
                "ticker": "SHEL.L",
                "name": "Shell plc",
                "sector": "Energy",
                "trailing_pe": 6.0,
                "price_to_book": 1.0,
                "dividend_yield": 0.07,
                "free_cashflow": 120,
                "market_cap": 1000,
                "enterprise_value": 900,
                "ebitda": 180,
                "return_on_equity": 0.18,
            },
        ]
    )


def test_resolve_scoring_sector_tolerates_nan_sector_and_name():
    """Library screen rows may carry float NaN for missing sector/name — must not raise."""
    import math

    assert resolve_scoring_sector("XYZ.L", float("nan"), float("nan")) is None
    assert resolve_scoring_sector("XYZ.L", None, math.nan) is None
    assert resolve_scoring_sector("AEP.L", float("nan"), "AEP Plantations Plc") == (
        AGRICULTURE_COMMODITIES_SECTOR
    )


def test_resolve_scoring_sector_remaps_aep_and_plantation_names():
    assert resolve_scoring_sector("AEP.L", "Consumer Defensive", "AEP Plantations Plc") == (
        AGRICULTURE_COMMODITIES_SECTOR
    )
    assert resolve_scoring_sector("XYZ.L", "Consumer Defensive", "Palm Oil Holdings Ltd") == (
        AGRICULTURE_COMMODITIES_SECTOR
    )
    assert (
        resolve_scoring_sector("XYZ.L", "Consumer Defensive", "Unilever PLC")
        == "Consumer Defensive"
    )
    assert resolve_scoring_sector("XYZ.L", "Energy", "Palm Oil Holdings Ltd") == "Energy"


def test_apply_sector_overrides_changes_sector_composite_score():
    universe = _consumer_defensive_universe_with_plantation()
    before = add_sector_scores(universe)
    aep_before = float(before.loc[before["ticker"] == "AEP.L", "sector_composite_score"].iloc[0])

    overridden = apply_sector_overrides(universe)
    assert (
        overridden.loc[overridden["ticker"] == "AEP.L", "sector"].iloc[0]
        == AGRICULTURE_COMMODITIES_SECTOR
    )
    assert (
        overridden.loc[overridden["ticker"] == "AEP.L", "source_sector"].iloc[0]
        == "Consumer Defensive"
    )

    after = add_sector_scores(overridden)
    aep_after = float(after.loc[after["ticker"] == "AEP.L", "sector_composite_score"].iloc[0])

    assert aep_before > 0.7
    assert aep_after < aep_before


def test_build_sector_cyclical_overlay_registry_tolerates_nan_sector_name():
    row = pd.Series({"ticker": "MISS.L", "name": float("nan"), "sector": float("nan")})
    registry = build_sector_cyclical_overlay_registry(row)
    assert registry["registry_version"] == 1
    assert isinstance(registry["active_hook_ids"], list)


def test_build_sector_cyclical_overlay_registry_flags_plantation_peer_group():
    row = pd.Series(
        {
            "ticker": "AEP.L",
            "name": "AEP Plantations Plc",
            "sector": AGRICULTURE_COMMODITIES_SECTOR,
            "source_sector": "Consumer Defensive",
        }
    )
    registry = build_sector_cyclical_overlay_registry(row)
    assert registry["registry_version"] == 1
    assert HOOK_AGRICULTURE_COMMODITIES_PLANTATION in registry["active_hook_ids"]
    plantation = next(
        h for h in registry["hooks"] if h["id"] == HOOK_AGRICULTURE_COMMODITIES_PLANTATION
    )
    assert plantation["scoring_sector"] == AGRICULTURE_COMMODITIES_SECTOR
    assert plantation["peer_group_override"] is True


def test_eng_20261221_02_plantation_sector_override_export_overlay():
    """eng-20261221-02: plantation/agri issuers remap off Consumer Defensive peer scoring."""
    universe = _consumer_defensive_universe_with_plantation()
    overridden = apply_sector_overrides(universe)
    aep_row = overridden.loc[overridden["ticker"] == "AEP.L"].iloc[0]

    registry = build_sector_cyclical_overlay_registry(aep_row)
    plantation = next(
        h for h in registry["hooks"] if h["id"] == HOOK_AGRICULTURE_COMMODITIES_PLANTATION
    )
    assert plantation["active"] is True
    assert plantation["peer_group_override"] is True

    assert resolve_scoring_sector(
        "XYZ.L", "Consumer Defensive", "Global Agricultural Commodities Ltd"
    ) == (AGRICULTURE_COMMODITIES_SECTOR)


def test_eng_20261222_02_aep_sector_override_map_export_overlay():
    """eng-20261222-02: AEP.L ticker map remaps off Consumer Defensive for export overlay."""
    assert TICKER_SECTOR_OVERRIDES["AEP.L"] == AGRICULTURE_COMMODITIES_SECTOR
    universe = _consumer_defensive_universe_with_plantation()
    overridden = apply_sector_overrides(universe)
    aep = overridden.loc[overridden["ticker"] == "AEP.L"].iloc[0]
    assert aep["sector"] == AGRICULTURE_COMMODITIES_SECTOR
    assert aep["source_sector"] == "Consumer Defensive"
    registry = build_sector_cyclical_overlay_registry(aep)
    assert HOOK_AGRICULTURE_COMMODITIES_PLANTATION in registry["active_hook_ids"]


def test_eng_20261227_01_remapped_plantation_sector_export_overlay():
    """eng-20261227-01: post-screen exports keep Yahoo source sector and peer override flags."""
    assert (
        classification_source_sector_for_row(
            "AEP.L",
            AGRICULTURE_COMMODITIES_SECTOR,
            "AEP Plantations Plc",
        )
        == "Consumer Defensive"
    )
    row = pd.Series(
        {
            "ticker": "AEP.L",
            "name": "AEP Plantations Plc",
            "sector": AGRICULTURE_COMMODITIES_SECTOR,
        }
    )
    registry = build_sector_cyclical_overlay_registry(row)
    plantation = next(
        h for h in registry["hooks"] if h["id"] == HOOK_AGRICULTURE_COMMODITIES_PLANTATION
    )
    assert plantation["peer_group_override"] is True
    assert plantation["scoring_sector"] == AGRICULTURE_COMMODITIES_SECTOR

    snapshot = {
        "ticker": "AEP.L",
        "name": "AEP Plantations Plc",
        "sector": AGRICULTURE_COMMODITIES_SECTOR,
        "signal": "strong_buy",
        "adjusted_signal": "strong_buy",
    }
    enforced = enforce_fcf_basis_in_snapshot(snapshot)
    assert enforced["source_sector"] == "Consumer Defensive"
    assert enforced["scoring_sector"] == AGRICULTURE_COMMODITIES_SECTOR
    assert enforced["peer_group_override"] is True


def test_enrich_signals_with_sector_cyclical_overlay_registry_uk_contractor():
    signals = pd.DataFrame(
        [
            {
                "ticker": "COST.L",
                "name": "Costain Group PLC",
                "sector": "Industrials",
                "signal": "buy",
                "uk_contractor": True,
                "uk_contractor_ch_backlog_margin_cyclical_detected": True,
            }
        ]
    )
    enriched = enrich_signals_with_sector_cyclical_overlay_registry(signals, pd.DataFrame())
    assert HOOK_UK_CONTRACTOR_BACKLOG_MARGIN in enriched.iloc[0]["sector_cyclical_overlay_hooks"]
    registry = enriched.iloc[0]["sector_cyclical_overlay_registry"]
    contractor = next(h for h in registry["hooks"] if h["id"] == HOOK_UK_CONTRACTOR_BACKLOG_MARGIN)
    assert contractor["uk_contractor_ch_backlog_margin_cyclical_detected"] is True


def test_enrich_sector_cyclical_registry_healthcare_hook_lists_eligibility():
    signals = pd.DataFrame(
        [
            {
                "ticker": "PHAR.L",
                "name": "Pharma Co",
                "sector": "Healthcare",
                "signal": "hold",
                "free_cashflow": -10.0,
                "healthcare_overlay": True,
            }
        ]
    )
    model_results = pd.DataFrame(
        [
            {
                "ticker": "PHAR.L",
                "model_id": "piotroski_f",
                "passed": False,
                "score": 3 / 9,
                "reasons": "['F-Score=3/9']",
                "failed_criteria": "[]",
            }
        ]
    )
    enriched = enrich_signals_with_sector_cyclical_overlay_registry(signals, model_results)
    registry = enriched.iloc[0]["sector_cyclical_overlay_registry"]
    assert HOOK_HEALTHCARE_NEGATIVE_FCF_LOW_PIOTROSKI in registry["active_hook_ids"]
    healthcare = next(
        h for h in registry["hooks"] if h["id"] == HOOK_HEALTHCARE_NEGATIVE_FCF_LOW_PIOTROSKI
    )
    assert healthcare["triggered"] is True
    assert healthcare["overlay_applied"] is True


def test_primary_fcf_harmonization_before_sector_cyclical_registry():
    from value_investor.scoring.fcf_basis_overlay import (
        enrich_signals_with_primary_fcf_for_overlay_registry,
    )
    from value_investor.scoring.sector_cyclical_overlay_registry import (
        HOOK_HEALTHCARE_NEGATIVE_FCF_LOW_PIOTROSKI,
    )

    signals = pd.DataFrame(
        [
            {
                "ticker": "PHAR.L",
                "name": "Pharma Co",
                "sector": "Healthcare",
                "signal": "strong_buy",
                "free_cashflow": 200.0,
                "free_cashflow_screen_ttm": -40.0,
                "healthcare_overlay": True,
            }
        ]
    )
    model_results = pd.DataFrame(
        [
            {
                "ticker": "PHAR.L",
                "model_id": "piotroski_f",
                "passed": False,
                "score": 3 / 9,
                "reasons": "['F-Score=3/9']",
                "failed_criteria": "[]",
            }
        ]
    )
    harmonized = enrich_signals_with_primary_fcf_for_overlay_registry(signals)
    assert harmonized.iloc[0]["free_cashflow_screen_ttm"] == pytest.approx(-40.0)

    enriched = enrich_signals_with_sector_cyclical_overlay_registry(harmonized, model_results)
    healthcare = next(
        h
        for h in enriched.iloc[0]["sector_cyclical_overlay_registry"]["hooks"]
        if h["id"] == HOOK_HEALTHCARE_NEGATIVE_FCF_LOW_PIOTROSKI
    )
    assert healthcare["triggered"] is True


def test_enforce_sector_cyclical_registry_caps_healthcare_after_fcf_harmonize():
    """eng-20261221-04: export tail must cap when harmonized screen TTM is negative."""
    from value_investor.scoring.fcf import enforce_sector_cyclical_overlay_registry_in_snapshot

    snapshot = {
        "ticker": "PHAR.L",
        "sector": "Healthcare",
        "signal": "strong_buy",
        "adjusted_signal": "strong_buy",
        "free_cashflow": 119_000_000.0,
        "healthcare_overlay": False,
        "fcf": {"screen_ttm": -66_125_000.0, "filing_aligned": 119_000_000.0},
    }
    model_results = pd.DataFrame(
        [
            {
                "ticker": "PHAR.L",
                "model_id": "piotroski_f",
                "passed": False,
                "score": 3 / 9,
                "reasons": "['F-Score=3/9']",
                "failed_criteria": "[]",
            }
        ]
    )

    guarded = enforce_sector_cyclical_overlay_registry_in_snapshot(
        snapshot,
        model_results=model_results,
        fcf_bundle=snapshot["fcf"],
    )

    assert guarded["healthcare_overlay"] is True
    assert guarded["adjusted_signal"] == "buy"
    registry = guarded["sector_cyclical_overlay_registry"]
    healthcare = next(
        h for h in registry["hooks"] if h["id"] == HOOK_HEALTHCARE_NEGATIVE_FCF_LOW_PIOTROSKI
    )
    assert healthcare["triggered"] is True
    assert healthcare["overlay_applied"] is True


def test_apply_healthcare_export_enforcement_caps_stale_strong_buy():
    from value_investor.scoring.healthcare_overlay import apply_healthcare_export_enforcement

    overlay, adjusted = apply_healthcare_export_enforcement(
        signal="strong_buy",
        adjusted_signal="strong_buy",
        sector="Healthcare",
        free_cashflow=-10.0,
        piotroski_f_score=3,
    )
    assert overlay is True
    assert adjusted == "buy"


def test_enforce_healthcare_negative_fcf_overlay_in_snapshot_ignores_primary_fcf():
    """eng-20261221-05: healthcare module caps export snapshots on screen TTM, not primary FCF."""
    from value_investor.scoring.healthcare_overlay import (
        enforce_healthcare_negative_fcf_overlay_in_snapshot,
    )

    snapshot = {
        "ticker": "PHAR.L",
        "sector": "Health Care",
        "signal": "strong_buy",
        "adjusted_signal": "strong_buy",
        "free_cashflow": 119_000_000.0,
        "free_cashflow_screen_ttm": -66_125_000.0,
        "primary_fcf": 119_000_000.0,
        "healthcare_overlay": False,
    }
    model_results = pd.DataFrame(
        [
            {
                "ticker": "PHAR.L",
                "model_id": "piotroski_f",
                "passed": False,
                "score": 4 / 9,
                "reasons": "['F-Score=4/9']",
                "failed_criteria": "[]",
            }
        ]
    )

    guarded = enforce_healthcare_negative_fcf_overlay_in_snapshot(
        snapshot,
        model_results=model_results,
    )

    assert guarded["healthcare_overlay"] is True
    assert guarded["adjusted_signal"] == "buy"


def test_apply_uk_contractor_cyclical_export_enforcement_caps_stale_strong_buy():
    """eng-20261110-07: snapshot export re-caps UK contractor cyclical overlays."""
    from value_investor.scoring.uk_contractor_overlay import (
        apply_uk_contractor_cyclical_export_enforcement,
    )

    overlay, adjusted = apply_uk_contractor_cyclical_export_enforcement(
        signal="strong_buy",
        adjusted_signal="strong_buy",
        uk_contractor=True,
        passed_families="cheapness,quality,dividend,garp,risk",
        ch_backlog_margin_cyclical_detected=True,
        public_capex_detected=False,
        revenue_fcf_warning=False,
    )
    assert overlay is True
    assert adjusted == "buy"


def test_enforce_fcf_basis_in_snapshot_applies_uk_contractor_cyclical_overlay():
    """eng-20261110-07: stale export without cyclical flag gets UK contractor cap."""
    snapshot = {
        "ticker": "COST.L",
        "name": "Costain Group PLC",
        "sector": "Industrials",
        "signal": "strong_buy",
        "adjusted_signal": "strong_buy",
        "conviction_score": 0.44,
        "passed_families": "cheapness,quality,dividend,garp,risk",
        "uk_contractor": True,
        "public_capex_exposure_detected": True,
        "filing_mix_notes_confirmed": False,
        "revenue_growth_filing_pct": -0.16,
        "free_cashflow": 63.1e6,
        "free_cashflow_prev": 40.0e6,
        "cyclical_exposure_overlay": False,
        "cash_conversion_overlay": False,
    }
    enforced = enforce_fcf_basis_in_snapshot(snapshot)
    assert enforced["uk_contractor_revenue_fcf_warning"] is True
    assert enforced["cyclical_exposure_overlay"] is True
    assert enforced["cash_conversion_overlay"] is True
    assert enforced["adjusted_signal"] == "buy"
    assert enforced["conviction_score"] == pytest.approx(0.44)


def test_enforce_fcf_basis_in_snapshot_applies_uk_contractor_ch_backlog_overlay():
    """eng-20261110-07: MGNS-style CH backlog/margin cyclical hook on export."""
    snapshot = {
        "ticker": "MGNS.L",
        "name": "Morgan Sindall Group PLC",
        "sector": "Industrials",
        "signal": "strong_buy",
        "adjusted_signal": "strong_buy",
        "passed_families": "cheapness,quality,dividend,garp,risk",
        "uk_contractor": True,
        "uk_contractor_ch_backlog_margin_cyclical_detected": True,
        "cyclical_exposure_overlay": False,
    }
    enforced = enforce_fcf_basis_in_snapshot(snapshot)
    assert enforced["cyclical_exposure_overlay"] is True
    assert enforced["adjusted_signal"] == "buy"


def test_uk_contractor_overlay_retriggered_after_primary_fcf_harmonization():
    """eng-20261115-07: harmonised screen TTM must re-trigger UK contractor revenue/FCF warning."""
    from value_investor.scoring.uk_contractor_overlay import (
        enrich_signals_with_uk_contractor_detection,
        refresh_uk_contractor_overlays_after_primary_fcf,
    )

    signals = pd.DataFrame(
        [
            {
                "ticker": "COST.L",
                "name": "Costain Group PLC",
                "sector": "Industrials",
                "uk_contractor": True,
                "public_capex_exposure_detected": True,
                "filing_mix_notes_confirmed": False,
                "revenue_growth_filing_pct": -0.16,
                "free_cashflow": 35.0e6,
                "free_cashflow_prev": 40.0e6,
            }
        ]
    )
    early = enrich_signals_with_uk_contractor_detection(signals)
    assert not bool(early.iloc[0]["uk_contractor_revenue_fcf_warning"])

    harmonized = early.copy()
    harmonized["free_cashflow_screen_ttm"] = 63.1e6
    refreshed = refresh_uk_contractor_overlays_after_primary_fcf(harmonized)
    assert bool(refreshed.iloc[0]["uk_contractor_revenue_fcf_warning"]) is True


def test_enforce_fcf_basis_in_snapshot_backfills_uk_contractor_taxonomy():
    """eng-20261115-07: stale export without uk_contractor flag still caps public-capex contractors."""
    snapshot = {
        "ticker": "COST.L",
        "name": "Costain Group PLC",
        "sector": "Industrials",
        "signal": "strong_buy",
        "adjusted_signal": "strong_buy",
        "passed_families": "cheapness,quality,dividend,garp,risk",
        "public_capex_exposure_detected": True,
        "filing_mix_notes_confirmed": False,
        "revenue_growth_filing_pct": -0.16,
        "free_cashflow": 63.1e6,
        "free_cashflow_prev": 40.0e6,
        "cyclical_exposure_overlay": False,
        "cash_conversion_overlay": False,
    }
    enforced = enforce_fcf_basis_in_snapshot(snapshot)
    assert enforced["uk_contractor"] is True
    assert enforced["uk_contractor_revenue_fcf_warning"] is True
    assert enforced["cyclical_exposure_overlay"] is True
    assert enforced["cash_conversion_overlay"] is True
    assert enforced["adjusted_signal"] == "buy"


def test_enforce_fcf_basis_in_snapshot_persists_uk_contractor_and_scoring_sector():
    """eng-20261125-04: stale export rows must persist contractor taxonomy and sector override."""
    snapshot = {
        "ticker": "AEP.L",
        "name": "AEP Plantations Plc",
        "sector": "Consumer Defensive",
        "signal": "strong_buy",
        "adjusted_signal": "buy",
        "sector_cyclical_overlay_registry": {},
    }
    enforced = enforce_fcf_basis_in_snapshot(snapshot)
    assert enforced["uk_contractor"] is False
    assert enforced["public_capex_exposure_detected"] is False
    assert enforced["public_capex"] is False
    assert enforced["scoring_sector"] == AGRICULTURE_COMMODITIES_SECTOR
    assert enforced["peer_group_override"] is True
    registry = enforced["sector_cyclical_overlay_registry"]
    assert HOOK_AGRICULTURE_COMMODITIES_PLANTATION in registry["active_hook_ids"]
    plantation = next(
        h for h in registry["hooks"] if h["id"] == HOOK_AGRICULTURE_COMMODITIES_PLANTATION
    )
    assert plantation["scoring_sector"] == AGRICULTURE_COMMODITIES_SECTOR
    assert plantation["peer_group_override"] is True


def test_write_screening_snapshot_persists_contractor_taxonomy_from_stale_report(
    tmp_path: Path,
):
    """eng-20261125-04: research-sync writes must not drop uk_contractor / public_capex."""

    from value_investor.storage import read_json

    sources = tmp_path / "research" / "COST.L" / "sources"
    snapshot = {
        "ticker": "COST.L",
        "name": "Costain Group PLC",
        "sector": "Industrials",
        "signal": "strong_buy",
        "adjusted_signal": "strong_buy",
        "passed_families": "cheapness,quality,dividend,garp,risk",
        "public_capex_exposure_detected": True,
        "revenue_growth_filing_pct": -0.16,
        "free_cashflow": 63.1e6,
        "free_cashflow_prev": 40.0e6,
        "filing_mix_notes_confirmed": False,
        "sector_cyclical_overlay_registry": {},
    }
    write_screening_snapshot(sources, snapshot)
    persisted = read_json(sources / "screening_snapshot.json")
    assert persisted["uk_contractor"] is True
    assert persisted["public_capex_exposure_detected"] is True
    assert persisted["public_capex"] is True
    assert (
        HOOK_UK_CONTRACTOR_BACKLOG_MARGIN
        in persisted["sector_cyclical_overlay_registry"]["active_hook_ids"]
    )


def test_enrich_signals_with_healthcare_overlay_caps_adjusted_signal():
    signals = pd.DataFrame(
        [
            {
                "ticker": "PHAR.L",
                "name": "Pharma Weak Ltd",
                "sector": "Healthcare",
                "signal": "strong_buy",
                "free_cashflow": -80.0,
            }
        ]
    )
    model_results = pd.DataFrame(
        [
            {
                "ticker": "PHAR.L",
                "model_id": "piotroski_f",
                "model_name": "Piotroski F-Score",
                "passed": False,
                "score": 4 / 9,
                "reasons": "['F-Score=4/9']",
                "failed_criteria": "['F-Score 4/9 below 7']",
            },
        ]
    )

    enriched = enrich_signals_with_healthcare_overlay(signals, model_results)

    assert enriched.iloc[0]["signal"] == "strong_buy"
    assert bool(enriched.iloc[0]["healthcare_overlay"]) is True
    assert enriched.iloc[0]["adjusted_signal"] == "buy"


def test_enrich_signals_with_healthcare_overlay_after_research():
    signals = pd.DataFrame(
        [
            {
                "ticker": "PHAR.L",
                "name": "Pharma Weak Ltd",
                "sector": "Healthcare",
                "signal": "strong_buy",
                "free_cashflow": -80.0,
                "adjusted_signal": "strong_buy",
                "research_verdict": "accumulate",
            }
        ]
    )
    model_results = pd.DataFrame(
        [
            {
                "ticker": "PHAR.L",
                "model_id": "piotroski_f",
                "model_name": "Piotroski F-Score",
                "passed": False,
                "score": 2 / 9,
                "reasons": "['F-Score=2/9']",
                "failed_criteria": "['F-Score 2/9 below 7']",
            },
        ]
    )

    enriched = enrich_signals_with_healthcare_overlay(signals, model_results)

    assert bool(enriched.iloc[0]["healthcare_overlay"]) is True
    assert enriched.iloc[0]["adjusted_signal"] == "buy"


def test_enrich_signals_with_cash_conversion_overlay_caps_adjusted_signal():
    signals = pd.DataFrame(
        [
            {
                "ticker": "HIK.L",
                "name": "Hikma Pharmaceuticals PLC",
                "sector": "Health Care",
                "signal": "strong_buy",
                "free_cashflow": -66.1,
                "shares_outstanding": 240_000_000,
                "shares_outstanding_prev": 245_000_000,
            }
        ]
    )
    model_results = pd.DataFrame(
        [
            {
                "ticker": "HIK.L",
                "model_id": "dividend_growth",
                "model_name": "Dividend Growth",
                "passed": True,
                "score": 0.8,
                "reasons": "['dividend payer: yield=3.9%']",
                "failed_criteria": "[]",
            },
        ]
    )

    enriched = enrich_signals_with_cash_conversion_overlay(signals, model_results)

    assert enriched.iloc[0]["signal"] == "strong_buy"
    assert bool(enriched.iloc[0]["cash_conversion_overlay"]) is True
    assert enriched.iloc[0]["adjusted_signal"] == "buy"


def test_enrich_signals_with_cash_conversion_overlay_after_healthcare():
    signals = pd.DataFrame(
        [
            {
                "ticker": "HIK.L",
                "name": "Hikma Pharmaceuticals PLC",
                "sector": "Health Care",
                "signal": "strong_buy",
                "free_cashflow": -66.1,
                "shares_outstanding": 240_000_000,
                "shares_outstanding_prev": 245_000_000,
            }
        ]
    )
    model_results = pd.DataFrame(
        [
            {
                "ticker": "HIK.L",
                "model_id": "dividend_growth",
                "model_name": "Dividend Growth",
                "passed": True,
                "score": 0.8,
                "reasons": "['dividend payer: yield=3.9%']",
                "failed_criteria": "[]",
            },
            {
                "ticker": "HIK.L",
                "model_id": "piotroski_f",
                "model_name": "Piotroski F-Score",
                "passed": False,
                "score": 6 / 9,
                "reasons": "['F-Score=6/9']",
                "failed_criteria": "['F-Score 6/9 below 7']",
            },
        ]
    )

    enriched = enrich_signals_with_healthcare_overlay(signals, model_results)
    enriched = enrich_signals_with_cash_conversion_overlay(enriched, model_results)

    assert bool(enriched.iloc[0]["healthcare_overlay"]) is False
    assert bool(enriched.iloc[0]["cash_conversion_overlay"]) is True
    assert enriched.iloc[0]["adjusted_signal"] == "buy"


def test_healthcare_overlay_retriggered_after_primary_fcf_harmonization():
    """eng-20261115-06: harmonised negative screen TTM must cap healthcare strong buys."""
    from value_investor.scoring.healthcare_overlay import (
        refresh_healthcare_overlays_after_primary_fcf,
    )

    signals = pd.DataFrame(
        [
            {
                "ticker": "PHAR.L",
                "name": "Pharma Co",
                "sector": "Healthcare",
                "signal": "strong_buy",
                "free_cashflow": 200.0,
            }
        ]
    )
    model_results = pd.DataFrame(
        [
            {
                "ticker": "PHAR.L",
                "model_id": "piotroski_f",
                "model_name": "Piotroski F-Score",
                "passed": False,
                "score": 3 / 9,
                "reasons": "['F-Score=3/9']",
                "failed_criteria": "['F-Score 3/9 below 7']",
            },
        ]
    )

    early = enrich_signals_with_healthcare_overlay(signals, model_results)
    assert not bool(early.iloc[0]["healthcare_overlay"])

    harmonized = early.copy()
    harmonized["free_cashflow_screen_ttm"] = -40.0
    harmonized["free_cashflow"] = 380.0
    harmonized["primary_fcf"] = 380.0

    refreshed = refresh_healthcare_overlays_after_primary_fcf(harmonized, model_results)
    assert bool(refreshed.iloc[0]["healthcare_overlay"]) is True
    assert refreshed.iloc[0]["adjusted_signal"] == "buy"


def test_trailing_free_cashflow_for_healthcare_ignores_primary_fcf():
    """eng-20261210-03: healthcare trigger uses screen TTM, not reconciled primary_fcf."""
    from value_investor.scoring.healthcare_overlay import (
        healthcare_overlay_triggered,
        trailing_free_cashflow_for_healthcare_overlay,
    )

    row = pd.Series(
        {
            "free_cashflow": 500.0,
            "free_cashflow_screen_ttm": -40.0,
            "primary_fcf": 500.0,
        }
    )
    assert trailing_free_cashflow_for_healthcare_overlay(row) == -40.0
    assert healthcare_overlay_triggered(
        sector="Healthcare",
        free_cashflow=-40.0,
        piotroski_f_score=3,
    )

    filing_only = pd.Series({"primary_fcf": -40.0, "free_cashflow": 500.0})
    assert trailing_free_cashflow_for_healthcare_overlay(filing_only) == 500.0


def test_refresh_healthcare_overlays_after_primary_fcf_reapplies_price_erosion():
    """eng-20261210-03: post-FCF refresh must re-stack healthcare price-erosion caps."""
    from value_investor.scoring.healthcare_overlay import (
        refresh_healthcare_overlays_after_primary_fcf,
    )

    signals = pd.DataFrame(
        [
            {
                "ticker": "HIK.L",
                "name": "Hikma Pharmaceuticals PLC",
                "sector": "Health Care",
                "signal": "strong_buy",
                "adjusted_signal": "strong_buy",
                "passed_families": "quality,dividend,garp,risk",
                "free_cashflow": 119_000_000.0,
                "healthcare_price_erosion_detected": True,
            }
        ]
    )
    model_results = pd.DataFrame(
        [
            {
                "ticker": "HIK.L",
                "model_id": model_id,
                "passed": False,
                "score": 0.2,
            }
            for model_id in ("high_dividend", "fcf_yield", "earnings_yield", "low_pe_high_yield")
        ]
        + [
            {
                "ticker": "HIK.L",
                "model_id": "piotroski_f",
                "passed": True,
                "score": 6 / 9,
                "reasons": "['F-Score=6/9']",
                "failed_criteria": "[]",
            },
        ]
    )

    refreshed = refresh_healthcare_overlays_after_primary_fcf(signals, model_results)
    assert bool(refreshed.iloc[0]["healthcare_price_erosion_overlay"]) is True
    assert refreshed.iloc[0]["adjusted_signal"] == "buy"


def test_enrich_signals_with_healthcare_overlay_uses_trailing_fcf():
    """Cap on negative screen TTM even when canonical free_cashflow on the row is positive."""
    signals = pd.DataFrame(
        [
            {
                "ticker": "PHAR.L",
                "name": "Pharma Weak Ltd",
                "sector": "Health Care",
                "signal": "strong_buy",
                "free_cashflow": 119_000_000.0,
                "free_cashflow_screen_ttm": -66_125_000.0,
            }
        ]
    )
    model_results = pd.DataFrame(
        [
            {
                "ticker": "PHAR.L",
                "model_id": "piotroski_f",
                "model_name": "Piotroski F-Score",
                "passed": False,
                "score": 3 / 9,
                "reasons": "['F-Score=3/9']",
                "failed_criteria": "['F-Score 3/9 below 7']",
            },
        ]
    )

    enriched = enrich_signals_with_healthcare_overlay(signals, model_results)

    assert bool(enriched.iloc[0]["healthcare_overlay"]) is True
    assert enriched.iloc[0]["adjusted_signal"] == "buy"


def test_enrich_signals_with_cash_conversion_overlay_uses_trailing_fcf():
    """Cap on negative screen TTM even when canonical free_cashflow on the row is positive."""
    signals = pd.DataFrame(
        [
            {
                "ticker": "HIK.L",
                "name": "Hikma Pharmaceuticals PLC",
                "sector": "Health Care",
                "signal": "strong_buy",
                "free_cashflow": 119_000_000.0,
                "free_cashflow_screen_ttm": -66_125_000.0,
                "shares_outstanding": 240_000_000,
                "shares_outstanding_prev": 245_000_000,
            }
        ]
    )
    model_results = pd.DataFrame(
        [
            {
                "ticker": "HIK.L",
                "model_id": "dividend_growth",
                "model_name": "Dividend Growth",
                "passed": True,
                "score": 0.8,
                "reasons": "['dividend payer: yield=3.9%']",
                "failed_criteria": "[]",
            },
        ]
    )

    enriched = enrich_signals_with_cash_conversion_overlay(signals, model_results)

    assert enriched.iloc[0]["signal"] == "strong_buy"
    assert bool(enriched.iloc[0]["cash_conversion_overlay"]) is True
    assert enriched.iloc[0]["adjusted_signal"] == "buy"


def test_enrich_universe_with_canonical_fcf_uses_cached_financials(tmp_path: Path):
    sources = tmp_path / "research" / "HIK.L" / "sources"
    sources.mkdir(parents=True)
    financials = {
        "ticker": "HIK.L",
        "cash_flow": {
            "2025": {
                "Operating Cash Flow": 436_000_000.0,
                "Capital Expenditure": -317_000_000.0,
                "Free Cash Flow": 119_000_000.0,
            }
        },
    }
    (sources / "financials_annual.json").write_text(json.dumps(financials), encoding="utf-8")

    universe = pd.DataFrame(
        [
            {
                "ticker": "HIK.L",
                "name": "Hikma Pharmaceuticals PLC",
                "free_cashflow": -66_125_000.0,
            },
            {"ticker": "OTHER.L", "name": "Other plc", "free_cashflow": 10_000_000.0},
        ]
    )

    enriched = enrich_universe_with_canonical_fcf(universe, tmp_path)
    hik = enriched[enriched["ticker"] == "HIK.L"].iloc[0]
    other = enriched[enriched["ticker"] == "OTHER.L"].iloc[0]

    assert hik["free_cashflow_screen_ttm"] == -66_125_000.0
    assert hik["free_cashflow"] == 119_000_000.0
    assert other["free_cashflow"] == 10_000_000.0


def test_enrich_universe_uses_filing_when_screen_and_filing_agree(tmp_path: Path):
    """Within-25% pairs count as agreement; prefer filing over Yahoo screen TTM."""
    sources = tmp_path / "research" / "CLOSE.L" / "sources"
    sources.mkdir(parents=True)
    financials = {
        "ticker": "CLOSE.L",
        "cash_flow": {
            "2025": {
                "Operating Cash Flow": 200_000_000.0,
                "Capital Expenditure": -100_000_000.0,
                "Free Cash Flow": 100_000_000.0,
            }
        },
    }
    (sources / "financials_annual.json").write_text(json.dumps(financials), encoding="utf-8")

    universe = pd.DataFrame(
        [{"ticker": "CLOSE.L", "name": "Close Match plc", "free_cashflow": 92_000_000.0}]
    )
    enriched = enrich_universe_with_canonical_fcf(universe, tmp_path)
    row = enriched.iloc[0]

    assert row["free_cashflow_screen_ttm"] == 92_000_000.0
    assert row["free_cashflow"] == 100_000_000.0


def test_enrich_universe_uses_filing_when_gap_exceeds_25_pct_without_divergence_flag(
    tmp_path: Path,
):
    sources = tmp_path / "research" / "GAP.L" / "sources"
    sources.mkdir(parents=True)
    financials = {
        "ticker": "GAP.L",
        "cash_flow": {
            "2025": {
                "Operating Cash Flow": 200_000_000.0,
                "Capital Expenditure": -100_000_000.0,
                "Free Cash Flow": 100_000_000.0,
            }
        },
    }
    (sources / "financials_annual.json").write_text(json.dumps(financials), encoding="utf-8")

    universe = pd.DataFrame(
        [{"ticker": "GAP.L", "name": "Gap Match plc", "free_cashflow": 70_000_000.0}]
    )
    enriched = enrich_universe_with_canonical_fcf(universe, tmp_path)
    row = enriched.iloc[0]

    assert fcf_filing_screen_mismatch(
        filing_aligned=100_000_000.0,
        screen_ttm=70_000_000.0,
        divergence_flagged=False,
    )
    assert row["free_cashflow_screen_ttm"] == 70_000_000.0
    assert row["free_cashflow"] == 100_000_000.0


def test_enrich_universe_with_filing_metrics_fills_ocf_and_adjusted_earnings(tmp_path: Path):
    sources = tmp_path / "research" / "MEGP.L" / "sources"
    sources.mkdir(parents=True)
    financials = {
        "ticker": "MEGP.L",
        "cash_flow": {
            "2025": {"Operating Cash Flow": 90_800_000.0, "Free Cash Flow": 55_000_000.0},
            "2024": {"Operating Cash Flow": 70_000_000.0},
        },
        "income_statement": {
            "2025": {"Normalized Income": 55_047_230.0, "Net Income": 56_572_000.0},
            "2024": {"Normalized Income": 50_000_000.0},
        },
    }
    (sources / "financials_annual.json").write_text(json.dumps(financials), encoding="utf-8")

    universe = pd.DataFrame(
        [
            {
                "ticker": "MEGP.L",
                "name": "ME Group International plc",
                "operating_cashflow": None,
                "free_cashflow": 15_565_750.0,
                "net_income": 56_572_000.0,
            }
        ]
    )

    enriched = enrich_universe_with_filing_metrics(universe, tmp_path)
    row = enriched.iloc[0]

    assert row["operating_cashflow"] == 90_800_000.0
    assert row["operating_cashflow_prev"] == 70_000_000.0
    assert row["net_income_adjusted"] == 55_047_230.0
    assert row["net_income_adjusted_prev"] == 50_000_000.0
    assert row["free_cashflow"] == 15_565_750.0


def test_enrich_universe_relabels_yahoo_normalized_income_growth_separate_from_adjusted_eps(
    tmp_path: Path,
):
    """MEGP-style: no adjusted EPS in filing bodies — Yahoo Normalized Income is not filing core."""
    sources = tmp_path / "research" / "MEGP.L" / "sources"
    sources.mkdir(parents=True)
    financials = {
        "ticker": "MEGP.L",
        "income_statement": {
            "2025": {"Normalized Income": 55_047_230.0, "Basic EPS": 0.1491},
            "2024": {"Normalized Income": 50_000_000.0, "Basic EPS": 0.15},
        },
    }
    (sources / "financials_annual.json").write_text(json.dumps(financials), encoding="utf-8")

    universe = pd.DataFrame(
        [{"ticker": "MEGP.L", "name": "ME Group International plc", "earnings_growth": -0.039}]
    )
    enriched = enrich_universe_with_filing_metrics(universe, tmp_path)
    row = enriched.iloc[0]

    assert row["yahoo_normalized_income_growth_pct"] == pytest.approx(0.100944603, rel=1e-4)
    assert row["adjusted_eps_growth_pct"] is None or pd.isna(row["adjusted_eps_growth_pct"])
    assert row["earnings_growth"] == pytest.approx(row["basic_eps_growth_pct"])
    assert row["earnings_growth"] != pytest.approx(row["yahoo_normalized_income_growth_pct"])
    assert row["earnings_growth_pct_source"] == "filing_basic_eps"
    assert row["earnings_growth_screen_ttm"] == pytest.approx(-0.039)


def test_enrich_signals_earnings_growth_overlay_yahoo_normalized_not_filing_core():
    signals = pd.DataFrame(
        [
            {
                "ticker": "MEGP.L",
                "trailing_pe": 7.9,
                "earnings_growth": -0.039,
                "basic_eps_growth_pct": -0.006,
                "yahoo_normalized_income_growth_pct": 0.1009,
            }
        ]
    )

    enriched = enrich_signals_with_earnings_growth_overlay(signals)

    assert bool(enriched.iloc[0]["earnings_growth_bps_divergence_warning"]) is False


def test_enrich_signals_earnings_basis_overlay_ignores_yahoo_normalized_income():
    signals = pd.DataFrame(
        [
            {
                "ticker": "MEGP.L",
                "signal": "strong_buy",
                "conviction_score": 0.6,
                "earnings_growth": -0.039,
                "basic_eps_growth_pct": -0.006,
                "yahoo_normalized_income_growth_pct": 0.1009,
            }
        ]
    )
    model_results = pd.DataFrame(
        [
            {
                "ticker": "MEGP.L",
                "model_id": "lynch_peg",
                "model_name": "Lynch PEG",
                "passed": False,
                "score": 0.2,
                "reasons": "[]",
                "failed_criteria": "['missing or negative earnings growth']",
            }
        ]
    )

    enriched = enrich_signals_with_earnings_basis_overlay(signals, model_results)

    assert bool(enriched.iloc[0]["earnings_basis_overlay"]) is False
    assert enriched.iloc[0]["adjusted_signal"] == "strong_buy"
    assert enriched.iloc[0]["conviction_score"] == pytest.approx(0.6)


def test_enrich_signals_with_dividend_yield_overlay_caps_megp_like_profile():
    signals = pd.DataFrame(
        [
            {
                "ticker": "MEGP.L",
                "name": "ME Group International plc",
                "sector": "Industrials",
                "signal": "strong_buy",
                "fcf_definition_divergence": True,
                "fcf_dividend_coverage_net": 0.84,
                "fcf_dividend_coverage_gross": 1.68,
            }
        ]
    )
    model_results = pd.DataFrame(
        [
            {
                "ticker": "MEGP.L",
                "model_id": "high_dividend",
                "model_name": "High Dividend Yield",
                "passed": True,
                "score": 0.9,
                "reasons": "['yield=7.6%']",
                "failed_criteria": "[]",
            },
            {
                "ticker": "MEGP.L",
                "model_id": "fcf_yield",
                "model_name": "FCF Yield",
                "passed": False,
                "score": 0.3,
                "reasons": "[]",
                "failed_criteria": "['FCF yield 3.7% below 5%']",
            },
            {
                "ticker": "MEGP.L",
                "model_id": "earnings_quality",
                "model_name": "Earnings Quality",
                "passed": False,
                "score": 0.5,
                "reasons": "[]",
                "failed_criteria": "['weak free-cash conversion']",
            },
        ]
    )

    enriched = enrich_signals_with_dividend_yield_overlay(signals, model_results)

    assert enriched.iloc[0]["signal"] == "strong_buy"
    assert bool(enriched.iloc[0]["dividend_yield_overlay"]) is True
    assert enriched.iloc[0]["adjusted_signal"] == "buy"
    assert enriched.iloc[0]["research_prompts"]
    assert "dual fcf/dividend cover" in enriched.iloc[0]["research_prompts"][0].lower()
    assert "0.84×" in enriched.iloc[0]["research_prompts"][0]


def test_enrich_signals_dividend_dual_fcf_research_prompt_requires_dividend_family():
    signals = pd.DataFrame(
        [
            {
                "ticker": "MEGP.L",
                "fcf_definition_divergence": True,
                "fcf_dividend_coverage_net": 0.84,
                "fcf_dividend_coverage_gross": 1.68,
            }
        ]
    )
    model_results = pd.DataFrame(
        [
            {
                "ticker": "MEGP.L",
                "model_id": "high_dividend",
                "passed": True,
                "score": 0.9,
                "reasons": "[]",
                "failed_criteria": "[]",
            }
        ]
    )
    enriched = enrich_signals_with_dividend_dual_fcf_research_prompts(signals, model_results)
    assert enriched.iloc[0]["research_prompts"]
    assert "statutory OCF−CapEx" in enriched.iloc[0]["research_prompts"][0]

    no_dividend_models = pd.DataFrame(
        [
            {
                "ticker": "MEGP.L",
                "model_id": "fcf_yield",
                "passed": True,
                "score": 0.9,
                "reasons": "[]",
                "failed_criteria": "[]",
            }
        ]
    )
    skipped = enrich_signals_with_dividend_dual_fcf_research_prompts(signals, no_dividend_models)
    assert skipped.iloc[0]["research_prompts"] == []


def test_write_screening_snapshot_dividend_dual_fcf_prompt_when_family_passes(tmp_path: Path):
    sources = tmp_path / "research" / "MEGP.L" / "sources"
    snapshot = {
        "ticker": "MEGP.L",
        "signal": "buy",
        "passed_families": "cheapness,quality,dividend,garp,risk",
        "fcf_dividend_coverage_net": 0.84,
        "fcf_dividend_coverage_gross": 1.68,
        "fcf_definition_divergence": True,
    }
    write_screening_snapshot(sources, snapshot)
    written = json.loads((sources / "screening_snapshot.json").read_text(encoding="utf-8"))
    assert written["research_prompts"]
    assert "management cash-generated−CapEx" in written["research_prompts"][0]


def test_parse_interim_eps_decline_pct_from_filing_prose():
    text = (
        "Diluted earnings per share of 6.48 pence, a decline of 3.9% "
        "(H1 2025: 6.74 pence per share)."
    )
    assert parse_interim_eps_decline_pct(text) == pytest.approx(0.039)


def test_enrich_universe_with_filing_metrics_extracts_interim_eps_decline(tmp_path: Path):
    sources = tmp_path / "research" / "MEGP.L" / "sources"
    filings_dir = sources / "filings" / "bodies"
    filings_dir.mkdir(parents=True)
    body_path = filings_dir / "interim.txt"
    body_path.write_text(
        "Diluted earnings per share of 6.48 pence, a decline of 3.9% "
        "(H1 2025: 6.74 pence per share).",
        encoding="utf-8",
    )
    (sources / "filings").mkdir(parents=True, exist_ok=True)
    (sources / "filings" / "filings_index.json").write_text(
        json.dumps(
            {
                "filings": [
                    {
                        "id": "interim",
                        "period": "interim",
                        "has_body": True,
                        "body_path": str(body_path),
                        "published_at": "2026-07-13",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    financials = {
        "cash_flow": {
            "2025": {
                "Operating Cash Flow": 90_762_000.0,
                "Free Cash Flow": 25_153_000.0,
                "Cash Dividends Paid": -29_769_000.0,
            }
        },
        "income_statement": {"2025": {"Normalized Income": 55_047_230.0}},
    }
    (sources / "financials_annual.json").write_text(json.dumps(financials), encoding="utf-8")

    universe = pd.DataFrame([{"ticker": "MEGP.L", "name": "ME Group International plc"}])
    enriched = enrich_universe_with_filing_metrics(universe, tmp_path)
    row = enriched.iloc[0]

    assert row["dividends_paid"] == pytest.approx(29_769_000.0)
    assert row["interim_eps_decline_pct"] == pytest.approx(0.039)


def test_enrich_signals_with_interim_quality_overlay_caps_megp_like_profile():
    signals = pd.DataFrame(
        [
            {
                "ticker": "MEGP.L",
                "name": "ME Group International plc",
                "sector": "Industrials",
                "signal": "strong_buy",
                "passed_families": "cheapness,quality,dividend,garp,risk",
                "free_cashflow": 25_153_000.0,
                "interim_eps_decline_pct": 0.039,
                "dividends_paid": 29_769_000.0,
            }
        ]
    )
    model_results = pd.DataFrame([])

    enriched = enrich_signals_with_interim_quality_overlay(signals, model_results)

    assert enriched.iloc[0]["signal"] == "strong_buy"
    assert bool(enriched.iloc[0]["interim_quality_overlay"]) is True
    assert enriched.iloc[0]["adjusted_signal"] == "buy"


def test_enrich_signals_with_interim_quality_overlay_not_triggered_without_interim_decline():
    signals = pd.DataFrame(
        [
            {
                "ticker": "MEGP.L",
                "signal": "strong_buy",
                "passed_families": "cheapness,quality,dividend,garp,risk",
                "free_cashflow": 25_153_000.0,
                "dividends_paid": 29_769_000.0,
            }
        ]
    )

    enriched = enrich_signals_with_interim_quality_overlay(signals, pd.DataFrame())

    assert bool(enriched.iloc[0]["interim_quality_overlay"]) is False
    assert enriched.iloc[0]["adjusted_signal"] == "strong_buy"


def test_enrich_signals_with_fcf_basis_overlay_caps_yield_inflated_strong_buy(tmp_path: Path):
    sources = tmp_path / "research" / "FGP.L" / "sources"
    filings = sources / "filings" / "bodies"
    filings.mkdir(parents=True)
    financials = {
        "ticker": "FGP.L",
        "cash_flow": {
            "2026": {
                "Operating Cash Flow": 615_600_000.0,
                "Capital Expenditure": -253_000_000.0,
                "Free Cash Flow": 362_600_000.0,
            }
        },
    }
    (sources / "financials_annual.json").write_text(json.dumps(financials), encoding="utf-8")
    (filings / "ir_results.txt").write_text(
        "Free Cash Flow of £113.5m before acquisitions and returns",
        encoding="utf-8",
    )
    (sources / "filings" / "filings_index.json").write_text(
        json.dumps(
            {
                "filings": [
                    {
                        "period": "annual",
                        "has_body": True,
                        "body_path": str(filings / "ir_results.txt"),
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    signals = pd.DataFrame(
        [
            {
                "ticker": "FGP.L",
                "signal": "strong_buy",
                "conviction_score": 0.6,
                "free_cashflow": 362_600_000.0,
                "free_cashflow_screen_ttm": 302_812_512.0,
            }
        ]
    )
    model_results = pd.DataFrame(
        [
            {
                "ticker": "FGP.L",
                "model_id": "fcf_yield",
                "model_name": "FCF Yield",
                "passed": True,
                "score": 0.9,
                "reasons": "['FCF yield=37.3%']",
                "failed_criteria": "[]",
            }
        ]
    )

    enriched = enrich_signals_with_fcf_basis_overlay(signals, model_results, output_dir=tmp_path)

    assert bool(enriched.iloc[0]["fcf_basis_overlay"]) is True
    assert enriched.iloc[0]["adjusted_signal"] == "buy"
    assert enriched.iloc[0]["conviction_score"] == pytest.approx(0.51)


def test_enrich_signals_with_fcf_basis_overlay_honours_action_note_mismatch_bree_style(
    tmp_path: Path,
):
    """Filing/screen can agree while company-adjusted diverges — overlay must still cap."""
    sources = tmp_path / "research" / "BREE.L" / "sources"
    filings = sources / "filings" / "bodies"
    filings.mkdir(parents=True)
    financials = {
        "ticker": "BREE.L",
        "cash_flow": {
            "2025": {
                "Operating Cash Flow": 150_000_000.0,
                "Capital Expenditure": -44_200_000.0,
                "Free Cash Flow": 105_800_000.0,
            }
        },
    }
    (sources / "financials_annual.json").write_text(json.dumps(financials), encoding="utf-8")
    (filings / "ir_results.txt").write_text(
        "Free Cash Flow of £133.2m before lease and acquisition adjustments",
        encoding="utf-8",
    )
    (sources / "filings" / "filings_index.json").write_text(
        json.dumps(
            {
                "filings": [
                    {
                        "period": "annual",
                        "has_body": True,
                        "body_path": str(filings / "ir_results.txt"),
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    signals = pd.DataFrame(
        [
            {
                "ticker": "BREE.L",
                "signal": "strong_buy",
                "conviction_score": 0.7,
                "free_cashflow": 107_800_000.0,
                "free_cashflow_screen_ttm": 107_800_000.0,
            }
        ]
    )
    model_results = pd.DataFrame(
        [
            {
                "ticker": "BREE.L",
                "model_id": "graham_enterprising",
                "model_name": "Graham Enterprising",
                "passed": True,
                "score": 0.8,
                "reasons": "[]",
                "failed_criteria": "[]",
            }
        ]
    )

    enriched = enrich_signals_with_fcf_basis_overlay(signals, model_results, output_dir=tmp_path)

    assert bool(enriched.iloc[0]["fcf_basis_overlay"]) is True
    assert enriched.iloc[0]["adjusted_signal"] == "buy"
    assert enriched.iloc[0]["conviction_score"] == pytest.approx(0.595)


def test_fcf_ttm_suppressed_flags_bree_style_screen_filing_gap(tmp_path: Path):
    """When Yahoo TTM is suppressed, IR £133.2m vs filing £105.8m must flag mismatch."""
    from value_investor.scoring.fcf import reconcile_fcf_for_ticker

    sources = tmp_path / "research" / "BREE.L" / "sources"
    filings = sources / "filings" / "bodies"
    filings.mkdir(parents=True)
    (sources / "financials_annual.json").write_text(
        json.dumps(
            {
                "ticker": "BREE.L",
                "quarterly_cashflow": {},
                "cash_flow": {
                    "2025": {
                        "Operating Cash Flow": 150_000_000.0,
                        "Capital Expenditure": -44_200_000.0,
                        "Free Cash Flow": 105_800_000.0,
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    (filings / "ir_results.txt").write_text(
        "Free Cash Flow of £133.2m before lease and acquisition adjustments",
        encoding="utf-8",
    )
    (sources / "filings" / "filings_index.json").write_text(
        json.dumps(
            {
                "filings": [
                    {
                        "period": "annual",
                        "has_body": True,
                        "body_path": str(filings / "ir_results.txt"),
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    bundle = reconcile_fcf_for_ticker(
        "BREE.L",
        screen_ttm=107_800_000.0,
        output_dir=tmp_path,
    )
    assert bundle["screen_ttm_unverified"] is True
    assert bundle["ttm_suppressed_screen_filing_mismatch"] is True
    assert bundle["filing_screen_mismatch"] is True
    assert bundle["fcf_divergence_flagged"] is True


def test_enrich_signals_with_fcf_basis_overlay_honours_universe_divergence_note(
    tmp_path: Path,
):
    """15% filing/screen gap triggers overlay to match FCF basis mismatch action notes."""
    sources = tmp_path / "research" / "BOWL.L" / "sources"
    sources.mkdir(parents=True)
    (sources / "financials_annual.json").write_text(
        json.dumps(
            {
                "ticker": "BOWL.L",
                "cash_flow": {
                    "2026": {
                        "Operating Cash Flow": 55_000_000.0,
                        "Capital Expenditure": -18_000_000.0,
                        "Free Cash Flow": 37_000_000.0,
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    signals = pd.DataFrame(
        [
            {
                "ticker": "BOWL.L",
                "signal": "buy",
                "conviction_score": 0.72,
                "free_cashflow": 37_000_000.0,
                "free_cashflow_screen_ttm": 43_800_000.0,
            }
        ]
    )
    model_results = pd.DataFrame(
        [
            {
                "ticker": "BOWL.L",
                "model_id": "graham_net_net",
                "model_name": "Graham",
                "passed": True,
                "score": 0.8,
                "reasons": "[]",
                "failed_criteria": "[]",
            }
        ]
    )

    enriched = enrich_signals_with_fcf_basis_overlay(signals, model_results, output_dir=tmp_path)

    assert bool(enriched.iloc[0]["fcf_basis_overlay"]) is True
    assert enriched.iloc[0]["adjusted_signal"] == "hold"
    assert enriched.iloc[0]["conviction_score"] == pytest.approx(0.72 * 0.85)


def test_enrich_signals_with_fcf_basis_overlay_caps_buy_on_dnlm_style_mismatch(
    tmp_path: Path,
):
    """Pipeline export must cap buy -> hold when universe-level FCF bases diverge."""
    sources = tmp_path / "research" / "DNLM.L" / "sources"
    filings = sources / "filings" / "bodies"
    filings.mkdir(parents=True)
    financials = {
        "ticker": "DNLM.L",
        "cash_flow": {
            "2025": {
                "Operating Cash Flow": 255_900_000.0,
                "Capital Expenditure": -44_500_000.0,
                "Free Cash Flow": 211_400_000.0,
            }
        },
    }
    (sources / "financials_annual.json").write_text(json.dumps(financials), encoding="utf-8")
    (filings / "annual_results.txt").write_text(
        "Company-adjusted free cash flow of £171.0m after working-capital normalisation",
        encoding="utf-8",
    )
    (sources / "filings" / "filings_index.json").write_text(
        json.dumps(
            {
                "filings": [
                    {
                        "period": "annual",
                        "has_body": True,
                        "body_path": str(filings / "annual_results.txt"),
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    signals = pd.DataFrame(
        [
            {
                "ticker": "DNLM.L",
                "signal": "buy",
                "conviction_score": 0.75,
                "free_cashflow": 171_000_000.0,
                "free_cashflow_screen_ttm": 163_900_000.0,
                "action_note": (
                    "Buy | FCF basis mismatch: filing £211.4M | screen TTM £163.9M | "
                    "company-adj £171M"
                ),
            }
        ]
    )
    model_results = pd.DataFrame(
        [
            {
                "ticker": "DNLM.L",
                "model_id": "fcf_yield",
                "model_name": "FCF Yield",
                "passed": True,
                "score": 0.8,
                "reasons": "[]",
                "failed_criteria": "[]",
            }
        ]
    )

    enriched = enrich_signals_with_fcf_basis_overlay(signals, model_results, output_dir=tmp_path)

    assert bool(enriched.iloc[0]["fcf_basis_overlay"]) is True
    assert enriched.iloc[0]["adjusted_signal"] == "hold"
    assert enriched.iloc[0]["conviction_score"] == pytest.approx(0.6375)


def test_parse_screen_ttm_from_action_note_gfrd_style():
    """Stale notes still expose Yahoo TTM after free_cashflow_screen_ttm is lost."""
    note = "Buy — neutral timing | FCF basis mismatch: filing £63.3M | screen TTM £50.0M"
    assert parse_screen_ttm_from_action_note(note) == pytest.approx(50_000_000.0)
    row = pd.Series({"free_cashflow": 63_300_000.0, "action_note": note})
    assert screen_ttm_from_row(row) == pytest.approx(50_000_000.0)


def test_enrich_signals_with_fcf_basis_overlay_honours_action_note_text_gfrd_style(
    tmp_path: Path,
):
    """Pipeline path: stale FCF mismatch note must still cap buy-tier signals."""
    sources = tmp_path / "research" / "GFRD.L" / "sources"
    sources.mkdir(parents=True)
    (sources / "financials_annual.json").write_text(
        json.dumps(
            {
                "ticker": "GFRD.L",
                "cash_flow": {
                    "2025": {
                        "Operating Cash Flow": 65_700_000.0,
                        "Capital Expenditure": -2_400_000.0,
                        "Free Cash Flow": 63_300_000.0,
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    signals = pd.DataFrame(
        [
            {
                "ticker": "GFRD.L",
                "signal": "buy",
                "conviction_score": 0.79,
                "free_cashflow": 63_300_000.0,
                "fcf_basis_overlay": False,
                "adjusted_signal": "buy",
                "action_note": (
                    "Buy — neutral timing | FCF basis mismatch: filing £63.3M | screen TTM £50.0M"
                ),
            }
        ]
    )
    model_results = pd.DataFrame(
        [
            {
                "ticker": "GFRD.L",
                "model_id": "fcf_yield",
                "model_name": "FCF Yield",
                "passed": True,
                "score": 0.8,
                "reasons": "[]",
                "failed_criteria": "[]",
            }
        ]
    )

    enriched = enrich_signals_with_fcf_basis_overlay(signals, model_results, output_dir=tmp_path)

    assert bool(enriched.iloc[0]["fcf_basis_overlay"]) is True
    assert enriched.iloc[0]["adjusted_signal"] == "hold"
    assert enriched.iloc[0]["conviction_score"] == pytest.approx(0.79 * 0.85)


def test_enrich_signals_with_fcf_basis_overlay_caps_rio_style_universe_gap(tmp_path: Path):
    """RIO.L-style ~20% filing/screen gap must cap strong_buy in pipeline signals export."""
    signals = pd.DataFrame(
        [
            {
                "ticker": "RIO.L",
                "signal": "strong_buy",
                "conviction_score": 0.6765,
                "free_cashflow": 4_497_000_000.0,
                "free_cashflow_screen_ttm": 3_595_500_000.0,
                "fcf_basis_overlay": False,
                "adjusted_signal": "strong_buy",
                "action_note": (
                    "Strong Buy — neutral timing | FCF basis mismatch: filing £4497M | "
                    "screen TTM £3595.5M"
                ),
            }
        ]
    )
    model_results = pd.DataFrame(
        [
            {
                "ticker": "RIO.L",
                "model_id": "fcf_yield",
                "model_name": "FCF Yield",
                "passed": True,
                "score": 0.8,
                "reasons": "[]",
                "failed_criteria": "[]",
            }
        ]
    )

    enriched = enrich_signals_with_fcf_basis_overlay(signals, model_results, output_dir=tmp_path)

    assert bool(enriched.iloc[0]["fcf_basis_overlay"]) is True
    assert enriched.iloc[0]["adjusted_signal"] == "buy"
    assert enriched.iloc[0]["conviction_score"] == pytest.approx(0.6765 * 0.85)


def test_write_screening_snapshot_enforces_rio_style_fcf_note(tmp_path: Path):
    """Persisted snapshots must not ship buy-tier beside an FCF mismatch action note."""
    sources = tmp_path / "research" / "RIO.L" / "sources"
    snapshot = {
        "ticker": "RIO.L",
        "signal": "strong_buy",
        "adjusted_signal": "strong_buy",
        "fcf_basis_overlay": False,
        "conviction_score": 0.6765,
        "action_note": (
            "Strong Buy — neutral timing | FCF basis mismatch: filing £4497M | screen TTM £3595.5M"
        ),
        "fcf": None,
        "key_metrics": {"FCF": "4497000000.0"},
    }
    write_screening_snapshot(sources, snapshot)
    written = json.loads((sources / "screening_snapshot.json").read_text(encoding="utf-8"))
    assert written["fcf_basis_overlay"] is True
    assert written["adjusted_signal"] == "buy"
    assert written["conviction_score"] == pytest.approx(0.6765 * 0.85)


def test_write_screening_snapshot_backfills_labelled_dual_fcf_dividend_coverage(tmp_path: Path):
    """Stale snapshots with scalar cover only must persist labelled statutory vs management ratios."""
    sources = tmp_path / "research" / "MEGP.L" / "sources"
    snapshot = {
        "ticker": "MEGP.L",
        "signal": "buy",
        "fcf_dividend_coverage_net": 0.84,
        "fcf_dividend_coverage_gross": 1.68,
        "fcf_definition_divergence": True,
    }
    write_screening_snapshot(sources, snapshot)
    written = json.loads((sources / "screening_snapshot.json").read_text(encoding="utf-8"))
    assert written["fcf_dividend_coverage"]["statutory_ocf_minus_capex"]["label"] == (
        "Statutory OCF−CapEx"
    )
    assert written["fcf_dividend_coverage"]["statutory_ocf_minus_capex"]["ratio"] == pytest.approx(
        0.84
    )
    assert written["fcf_dividend_coverage"]["management_cash_generated_minus_capex"][
        "ratio"
    ] == pytest.approx(1.68)
    assert written["research_prompts"]
    assert "dual fcf/dividend cover" in written["research_prompts"][0].lower()


def test_guard_signals_dataframe_persists_labelled_dual_fcf_dividend_coverage():
    """Run-history guard must not drop labelled dual cover built during export enforcement."""
    from value_investor.scoring.screening_export_guard import guard_signals_dataframe

    signals = pd.DataFrame(
        [
            {
                "ticker": "MEGP.L",
                "signal": "buy",
                "fcf_definition_divergence": True,
                "fcf_dividend_coverage_net": 0.84,
                "fcf_dividend_coverage_gross": 1.68,
            }
        ]
    )
    guarded = guard_signals_dataframe(signals, pd.DataFrame())
    row = guarded.iloc[0]
    labelled = row["fcf_dividend_coverage"]
    assert labelled["statutory_ocf_minus_capex"]["label"] == "Statutory OCF−CapEx"
    assert labelled["statutory_ocf_minus_capex"]["ratio"] == pytest.approx(0.84)
    assert labelled["management_cash_generated_minus_capex"]["ratio"] == pytest.approx(1.68)
    prompts = row["research_prompts"]
    assert prompts and "dual fcf/dividend cover" in str(prompts[0]).lower()


def test_guard_screening_snapshot_export_flags_headline_yield_fcf_mismatch():
    from value_investor.scoring.fcf import HEADLINE_DIVIDEND_YIELD_FCF_NOTE_MARKER
    from value_investor.scoring.screening_export_guard import guard_screening_snapshot_export

    filing_fcf = 31_800_000.0
    market_cap = 476_000_000.0
    dividends = 26_000_000.0
    cover = filing_fcf / dividends
    guarded = guard_screening_snapshot_export(
        {
            "ticker": "ALFA.L",
            "signal": "strong_buy",
            "adjusted_signal": "strong_buy",
            "conviction_score": 0.9,
            "market_cap": market_cap,
            "dividends_paid": dividends,
            "fcf_dividend_coverage_net": cover,
            "free_cashflow": filing_fcf,
            "screening_inputs": {"dividend_yield_raw": 0.91},
            "fcf": {"filing_aligned": filing_fcf, "currency": "GBP"},
        }
    )
    assert guarded.get("headline_dividend_yield_fcf_mismatch_flagged") is True
    assert HEADLINE_DIVIDEND_YIELD_FCF_NOTE_MARKER in str(guarded.get("action_note") or "")
    assert guarded["adjusted_signal"] == "strong_buy"


def test_write_screening_snapshot_persists_alfa_headline_yield_fcf_mismatch(tmp_path: Path):
    from value_investor.scoring.fcf import HEADLINE_DIVIDEND_YIELD_FCF_NOTE_MARKER

    sources = tmp_path / "research" / "ALFA.L" / "sources"
    filing_fcf = 31_800_000.0
    dividends = 26_000_000.0
    write_screening_snapshot(
        sources,
        {
            "ticker": "ALFA.L",
            "signal": "strong_buy",
            "adjusted_signal": "strong_buy",
            "market_cap": 476_000_000.0,
            "dividends_paid": dividends,
            "fcf_dividend_coverage_net": filing_fcf / dividends,
            "free_cashflow": filing_fcf,
            "screening_inputs": {"dividend_yield_raw": 0.91},
            "fcf": {"filing_aligned": filing_fcf, "currency": "GBP"},
        },
    )
    written = json.loads((sources / "screening_snapshot.json").read_text(encoding="utf-8"))
    assert written["headline_dividend_yield_fcf_mismatch_flagged"] is True
    assert HEADLINE_DIVIDEND_YIELD_FCF_NOTE_MARKER in str(written.get("action_note") or "")


def test_enforce_fcf_basis_recomputes_megp_net_cover_before_dividend_overlay():
    from value_investor.scoring.snapshot import enforce_fcf_basis_in_snapshot

    snapshot = {
        "ticker": "MEGP.L",
        "signal": "strong_buy",
        "adjusted_signal": "strong_buy",
        "conviction_score": 0.9,
        "fcf_definition_divergence": True,
        "fcf_dividend_coverage_net": 1.68,
        "fcf_dividend_coverage_gross": 1.68,
        "dividends_paid": 29_769_000.0,
        "free_cashflow": 15_565_750.0,
        "fcf": {
            "filing_aligned": 25_153_000.0,
            "screen_ttm": 15_565_750.0,
            "currency": "GBP",
            "fcf_definition_divergence": True,
        },
    }
    enforced = enforce_fcf_basis_in_snapshot(snapshot)
    assert enforced["fcf_dividend_coverage_net"] == pytest.approx(25_153_000.0 / 29_769_000.0)


def test_enforce_dividend_yield_family_flags_ordinary_vs_special_dps(tmp_path: Path):
    from value_investor.scoring.dividend_yield_overlay import (
        enforce_dividend_yield_family_in_snapshot,
    )

    ticker = "ZZORD.L"
    sources = tmp_path / "research" / ticker / "sources"
    sources.mkdir(parents=True)
    (sources / "ir_presentation_metrics.json").write_text(
        json.dumps(
            {
                "bridges": [{"bridge_type": "profit_to_cash_bridge", "period": "annual"}],
                "dividend_policy": [
                    {
                        "period": "annual",
                        "ordinary_dividend_pence": 1.5,
                        "total_dividend_pence": 4.6,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    enriched = enforce_dividend_yield_family_in_snapshot(
        {
            "ticker": ticker,
            "signal": "buy",
            "market_cap": 500_000_000.0,
            "dividends_paid": 20_000_000.0,
            "fcf_dividend_coverage_net": 1.2,
            "free_cashflow": 24_000_000.0,
            "screening_inputs": {"dividend_yield_raw": 0.04},
            "fcf": {"filing_aligned": 24_000_000.0, "currency": "GBP"},
        },
        output_dir=tmp_path,
    )
    assert enriched["dividend_ordinary_special_flagged"] is True
    assert enriched["dividend_ordinary_pence"] == pytest.approx(1.5)
    assert enriched["dividend_special_pence"] == pytest.approx(3.1)


def _itv_three_way_research_tree(tmp_path: Path) -> None:
    sources = tmp_path / "research" / "ITV.L" / "sources"
    filings = sources / "filings" / "bodies"
    filings.mkdir(parents=True)
    financials = {
        "cash_flow": {
            "2025": {
                "Operating Cash Flow": 202_000_000.0,
                "Capital Expenditure": -54_000_000.0,
                "Free Cash Flow": 148_000_000.0,
            }
        }
    }
    (sources / "financials_annual.json").write_text(json.dumps(financials), encoding="utf-8")
    (filings / "fy_results.txt").write_text(
        "Group adjusted free cash flow of £187.0m\nProfit to cash ratio 65% 83%\n",
        encoding="utf-8",
    )
    (sources / "filings" / "filings_index.json").write_text(
        json.dumps(
            {
                "filings": [
                    {
                        "period": "annual",
                        "has_body": True,
                        "body_path": str(filings / "fy_results.txt"),
                    }
                ]
            }
        ),
        encoding="utf-8",
    )


def test_enforce_fcf_three_way_conviction_in_snapshot_itv_style(tmp_path: Path):
    from value_investor.scoring.fcf_three_way_conviction_overlay import (
        enforce_fcf_three_way_conviction_in_snapshot,
    )

    _itv_three_way_research_tree(tmp_path)
    enforced = enforce_fcf_three_way_conviction_in_snapshot(
        {
            "ticker": "ITV.L",
            "conviction_score": 0.8,
            "free_cashflow": 148_000_000.0,
            "free_cashflow_screen_ttm": 280_000_000.0,
            "fcf_three_way_conviction_overlay": False,
        },
        output_dir=tmp_path,
    )
    assert enforced["fcf_three_way_conviction_overlay"] is True
    assert enforced["profit_to_cash_yoy_decline_pp"] == pytest.approx(18.0)
    assert enforced["conviction_score"] == pytest.approx(0.8 * 0.85)
    assert "fcf three-way mismatch" in enforced["action_note"].lower()


def test_write_screening_snapshot_enforces_fcf_three_way_conviction_overlay(tmp_path: Path):
    """Stale screening snapshots must re-apply three-way FCF conviction caps on export."""
    _itv_three_way_research_tree(tmp_path)
    sources = tmp_path / "research" / "ITV.L" / "sources"
    snapshot = {
        "ticker": "ITV.L",
        "signal": "buy",
        "conviction_score": 0.8,
        "free_cashflow": 148_000_000.0,
        "free_cashflow_screen_ttm": 280_000_000.0,
        "fcf_three_way_conviction_overlay": False,
    }
    write_screening_snapshot(sources, snapshot)
    written = json.loads((sources / "screening_snapshot.json").read_text(encoding="utf-8"))
    assert written["fcf_three_way_conviction_overlay"] is True
    assert written["profit_to_cash_yoy_decline_pp"] == pytest.approx(18.0)
    assert written["conviction_score"] < 0.8
    assert "fcf three-way mismatch" in written["action_note"].lower()


def test_enforce_fcf_basis_accepts_structured_piotroski_dict():
    """Export snapshots store piotroski_f_score as {score, components}, not an int."""
    enforced = enforce_fcf_basis_in_snapshot(
        {
            "ticker": "GEN.L",
            "signal": "hold",
            "adjusted_signal": "hold",
            "conviction_score": 0.4,
            "piotroski_f_score": {
                "score": 6,
                "max_score": 9,
                "passed": True,
                "components": [],
            },
        }
    )
    assert enforced["ticker"] == "GEN.L"
    assert enforced["piotroski_f_score"]["score"] == 6


def test_enforce_fcf_basis_in_snapshot_caps_pine_style_opposite_sign_buy():
    """Buy-tier rows with positive screen vs negative filing must fail closed on export."""
    enforced = enforce_fcf_basis_in_snapshot(
        {
            "ticker": "PINE.L",
            "signal": "buy",
            "adjusted_signal": "buy",
            "fcf_basis_overlay": False,
            "conviction_score": 0.45,
            "action_note": "Buy — neutral timing",
            "fcf": {
                "screen_ttm": 12_825_000.0,
                "filing_aligned": -4_600_000.0,
                "bridge_resolved": True,
                "policy_fcf": -4_600_000.0,
                "policy_basis": "filing_aligned",
            },
        }
    )
    assert enforced["fcf_basis_overlay"] is True
    assert enforced["adjusted_signal"] == "hold"


def test_enforce_fcf_basis_in_snapshot_without_research_verdict():
    """Stale snapshots with overlay=false must still honour FCF mismatch notes."""
    enforced = enforce_fcf_basis_in_snapshot(
        {
            "ticker": "RIO.L",
            "signal": "strong_buy",
            "adjusted_signal": "strong_buy",
            "fcf_basis_overlay": False,
            "conviction_score": 0.6765,
            "action_note": (
                "Strong Buy — neutral timing | FCF basis mismatch: filing £4497M | "
                "screen TTM £3595.5M"
            ),
        }
    )
    assert enforced["fcf_basis_overlay"] is True
    assert enforced["adjusted_signal"] == "buy"


def test_honour_fcf_action_notes_on_signals_caps_tpk_style_stale_row():
    """Pipeline export must honour persisted FCF mismatch notes when overlay flag is stale."""
    note = (
        "Buy — neutral timing | FCF basis mismatch: filing £298M | screen TTM £226.1M | "
        "Earnings growth basis divergence >300 bps: statutory -127.6% vs filing core -97.2%"
    )
    signals = pd.DataFrame(
        [
            {
                "ticker": "TPK.L",
                "signal": "buy",
                "adjusted_signal": "buy",
                "conviction_score": 0.4026,
                "fcf_basis_overlay": False,
                "action_note": note,
            }
        ]
    )

    honoured = honour_fcf_action_notes_on_signals(signals)

    assert bool(honoured.iloc[0]["fcf_basis_overlay"]) is True
    assert honoured.iloc[0]["adjusted_signal"] == "hold"
    assert honoured.iloc[0]["conviction_score"] == pytest.approx(0.4026 * 0.85)


def test_honour_fcf_action_notes_on_signals_caps_wix_style_stale_row():
    """WIX.L: pipeline export must honour FCF mismatch notes when overlay flag is stale."""
    note = (
        "Buy — neutral timing | FCF basis mismatch: filing £168.7M | screen TTM £133.9M | "
        "Earnings growth basis divergence >300 bps: statutory 118.2% vs filing core 99.8%"
    )
    signals = pd.DataFrame(
        [
            {
                "ticker": "WIX.L",
                "signal": "buy",
                "adjusted_signal": "buy",
                "conviction_score": 0.8304,
                "fcf_basis_overlay": False,
                "action_note": note,
            }
        ]
    )

    honoured = honour_fcf_action_notes_on_signals(signals)

    assert bool(honoured.iloc[0]["fcf_basis_overlay"]) is True
    assert honoured.iloc[0]["adjusted_signal"] == "hold"
    assert honoured.iloc[0]["conviction_score"] == pytest.approx(0.8304 * 0.85)


def test_honour_fcf_action_notes_on_signals_caps_wix_style_numeric_row_without_note():
    """WIX.L-style row FCF columns must cap buy even before action_note is stamped."""
    signals = pd.DataFrame(
        [
            {
                "ticker": "WIX.L",
                "signal": "buy",
                "adjusted_signal": "buy",
                "conviction_score": 0.8304,
                "fcf_basis_overlay": False,
                "action_note": "Buy — neutral timing",
                "free_cashflow": 168_700_000.0,
                "free_cashflow_screen_ttm": 133_900_000.0,
            }
        ]
    )

    honoured = honour_fcf_action_notes_on_signals(signals)

    assert bool(honoured.iloc[0]["fcf_basis_overlay"]) is True
    assert honoured.iloc[0]["adjusted_signal"] == "hold"


def test_scan_so_what_skips_paf_style_supportive_fcf_prose(tmp_path: Path):
    """Batched so-what scans must not queue enforcement when export would not cap."""
    from value_investor.so_what_closure import scan_so_what_issues

    note = (
        "Strong Buy — neutral timing | Research: Accumulate, Medium risk — "
        "Audited FY26 cash, buyback and filing-aligned FCF support the strong-buy screen; "
        "higher FY27 AISC, gold cyclicality and pending chair succession keep the research "
        "overlay below full strong buy."
    )
    findings = scan_so_what_issues(
        reports=[
            {
                "ticker": "PAF.L",
                "signal": "strong_buy",
                "adjusted_signal": "strong_buy",
                "fcf_basis_overlay": False,
                "action_note": note,
                "fcf": {
                    "screen_ttm": 327_180_512.0,
                    "filing_aligned": 340_848_000.0,
                },
            }
        ],
        artifacts_dir=tmp_path,
    )
    assert not any(f.kind == "fcf_note_without_overlay" for f in findings)


def test_harmonize_sector_overlay_prefers_snapshot_fcf_over_stale_bundle():
    """eng-20261115-05: registry harmonisation must not drop post-enforcement fcf fields."""
    from value_investor.scoring.fcf import harmonize_snapshot_fcf_for_sector_overlay_registry

    snapshot = {
        "ticker": "SRP.L",
        "free_cashflow": 361_200_000.0,
        "free_cashflow_screen_ttm": 361_200_000.0,
        "fcf": {
            "filing_aligned": 413_500_000.0,
            "screen_ttm": 361_200_000.0,
            "company_adjusted": 380_000_000.0,
            "bridge_resolved": True,
            "policy_fcf": 380_000_000.0,
            "policy_basis": "company_adjusted",
            "filing_screen_mismatch": True,
            "primary_fcf": 380_000_000.0,
            "primary_fcf_basis": "company_adjusted",
        },
    }
    stale_bundle = {"screen_ttm": 361_200_000.0}
    harmonized = harmonize_snapshot_fcf_for_sector_overlay_registry(
        snapshot,
        fcf_bundle=stale_bundle,
    )
    assert harmonized["primary_fcf"] == pytest.approx(380_000_000.0)
    assert harmonized["primary_fcf_basis"] == "company_adjusted"


def test_guard_screening_snapshot_export_surfaces_primary_fcf_basis(monkeypatch):
    """Export guard must stamp one auditable primary FCF basis on the overlay record."""
    from value_investor.scoring import screening_export_guard

    monkeypatch.setattr(
        screening_export_guard,
        "reconcile_fcf_for_ticker",
        lambda *args, **kwargs: {},
    )
    snapshot = {
        "ticker": "SRP.L",
        "signal": "buy",
        "adjusted_signal": "buy",
        "conviction_score": 0.75,
        "free_cashflow": 361_200_000.0,
        "free_cashflow_screen_ttm": 361_200_000.0,
        "fcf": {
            "filing_aligned": 413_500_000.0,
            "screen_ttm": 361_200_000.0,
            "company_adjusted": 380_000_000.0,
            "canonical": 380_000_000.0,
            "bridge_resolved": True,
            "policy_fcf": 380_000_000.0,
            "policy_basis": "company_adjusted",
            "filing_screen_mismatch": True,
        },
    }
    guarded = screening_export_guard.guard_screening_snapshot_export(snapshot)
    assert guarded["primary_fcf"] == pytest.approx(380_000_000.0)
    assert guarded["primary_fcf_basis"] == "company_adjusted"
    assert guarded["free_cashflow"] == pytest.approx(380_000_000.0)
    assert guarded["fcf"]["primary_fcf_basis"] == "company_adjusted"


def test_write_screening_snapshot_enforces_wix_style_fcf_note(tmp_path: Path):
    """Persisted WIX.L snapshots must not ship buy beside an FCF mismatch action note."""
    sources = tmp_path / "research" / "WIX.L" / "sources"
    snapshot = {
        "ticker": "WIX.L",
        "signal": "buy",
        "adjusted_signal": "buy",
        "fcf_basis_overlay": False,
        "conviction_score": 0.8304,
        "action_note": (
            "Buy — neutral timing | FCF basis mismatch: filing £168.7M | screen TTM £133.9M"
        ),
        "fcf": None,
        "key_metrics": {"FCF": "168700000.0", "free_cashflow_screen_ttm": "133900000.0"},
    }
    write_screening_snapshot(sources, snapshot)
    written = json.loads((sources / "screening_snapshot.json").read_text(encoding="utf-8"))
    assert written["fcf_basis_overlay"] is True
    assert written["adjusted_signal"] == "hold"
    assert written["conviction_score"] == pytest.approx(0.8304 * 0.85)


def test_enforce_fcf_basis_in_snapshot_without_research_verdict_wix_style():
    """Stale WIX.L snapshots with overlay=false must still honour FCF mismatch notes."""
    enforced = enforce_fcf_basis_in_snapshot(
        {
            "ticker": "WIX.L",
            "signal": "buy",
            "adjusted_signal": "buy",
            "fcf_basis_overlay": False,
            "conviction_score": 0.8304,
            "action_note": (
                "Buy — neutral timing | FCF basis mismatch: filing £168.7M | "
                "screen TTM £133.9M | Earnings growth basis divergence >300 bps: "
                "statutory 118.2% vs filing core 99.8%"
            ),
            "fcf": None,
            "key_metrics": {
                "FCF": "168700000.0",
                "free_cashflow_screen_ttm": "133900000.0",
            },
        }
    )
    assert enforced["fcf_basis_overlay"] is True
    assert enforced["adjusted_signal"] == "hold"
    assert enforced["conviction_score"] == pytest.approx(0.8304 * 0.85)


@pytest.mark.committed_data
def test_enrich_signals_with_fcf_basis_overlay_caps_wix_style_universe_gap(tmp_path: Path):
    """WIX.L-style ~21% filing/screen gap must cap buy in pipeline signals export."""
    signals = pd.DataFrame(
        [
            {
                "ticker": "WIX.L",
                "signal": "buy",
                "adjusted_signal": "buy",
                "conviction_score": 0.8304,
                "free_cashflow": 168_700_000.0,
                "free_cashflow_screen_ttm": 133_900_000.0,
                "fcf_basis_overlay": False,
            }
        ]
    )
    model_results = pd.DataFrame(
        [
            {
                "ticker": "WIX.L",
                "model_id": "fcf_yield",
                "model_name": "FCF Yield",
                "passed": True,
                "score": 0.8,
                "reasons": "[]",
                "failed_criteria": "[]",
            }
        ]
    )

    enriched = enrich_signals_with_fcf_basis_overlay(signals, model_results, output_dir=tmp_path)

    assert bool(enriched.iloc[0]["fcf_basis_overlay"]) is True
    assert enriched.iloc[0]["adjusted_signal"] == "hold"
    assert enriched.iloc[0]["conviction_score"] == pytest.approx(0.8304 * 0.85)


def test_enrich_signals_with_fcf_basis_overlay_honours_tpk_style_universe_gap(tmp_path: Path):
    """TPK.L-style 24% filing/screen gap must cap buy-tier signals in the pipeline."""
    sources = tmp_path / "research" / "TPK.L" / "sources"
    sources.mkdir(parents=True)
    (sources / "financials_annual.json").write_text(
        json.dumps(
            {
                "ticker": "TPK.L",
                "cash_flow": {
                    "2025": {
                        "Operating Cash Flow": 350_000_000.0,
                        "Capital Expenditure": -52_000_000.0,
                        "Free Cash Flow": 298_000_000.0,
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    signals = pd.DataFrame(
        [
            {
                "ticker": "TPK.L",
                "signal": "buy",
                "conviction_score": 0.4026,
                "free_cashflow": 298_000_000.0,
                "free_cashflow_screen_ttm": 226_100_000.0,
                "fcf_basis_overlay": False,
            }
        ]
    )
    model_results = pd.DataFrame(
        [
            {
                "ticker": "TPK.L",
                "model_id": "fcf_yield",
                "model_name": "FCF Yield",
                "passed": True,
                "score": 0.8,
                "reasons": "[]",
                "failed_criteria": "[]",
            }
        ]
    )

    enriched = enrich_signals_with_fcf_basis_overlay(signals, model_results, output_dir=tmp_path)

    assert bool(enriched.iloc[0]["fcf_basis_overlay"]) is True
    assert enriched.iloc[0]["adjusted_signal"] == "hold"
    assert enriched.iloc[0]["conviction_score"] == pytest.approx(0.4026 * 0.85)


def test_enrich_signals_with_fcf_basis_overlay_caps_sn_style_universe_gap(tmp_path: Path):
    """SN.L-style ~24% filing/screen gap must cap strong_buy in pipeline signals export."""
    signals = pd.DataFrame(
        [
            {
                "ticker": "SN.L",
                "signal": "strong_buy",
                "conviction_score": 0.7012,
                "free_cashflow": 852_000_000.0,
                "free_cashflow_screen_ttm": 1_059_000_000.0,
                "fcf_basis_overlay": False,
                "adjusted_signal": "strong_buy",
                "action_note": (
                    "Strong Buy — neutral timing | FCF basis mismatch: filing £852M | "
                    "screen TTM £1059M"
                ),
            }
        ]
    )
    model_results = pd.DataFrame(
        [
            {
                "ticker": "SN.L",
                "model_id": "fcf_yield",
                "model_name": "FCF Yield",
                "passed": True,
                "score": 0.8,
                "reasons": "[]",
                "failed_criteria": "[]",
            }
        ]
    )

    enriched = enrich_signals_with_fcf_basis_overlay(signals, model_results, output_dir=tmp_path)

    assert bool(enriched.iloc[0]["fcf_basis_overlay"]) is True
    assert enriched.iloc[0]["adjusted_signal"] == "buy"
    assert enriched.iloc[0]["conviction_score"] == pytest.approx(0.7012 * 0.85)


def test_write_screening_snapshot_enforces_sn_style_fcf_note(tmp_path: Path):
    """Persisted snapshots must not ship buy-tier beside an FCF mismatch action note."""
    sources = tmp_path / "research" / "SN.L" / "sources"
    snapshot = {
        "ticker": "SN.L",
        "signal": "strong_buy",
        "adjusted_signal": "strong_buy",
        "fcf_basis_overlay": False,
        "conviction_score": 0.7012,
        "action_note": (
            "Strong Buy — neutral timing | FCF basis mismatch: filing £852M | screen TTM £1059M"
        ),
        "fcf": None,
        "key_metrics": {"FCF": "852000000.0"},
    }
    write_screening_snapshot(sources, snapshot)
    written = json.loads((sources / "screening_snapshot.json").read_text(encoding="utf-8"))
    assert written["fcf_basis_overlay"] is True
    assert written["adjusted_signal"] == "buy"
    assert written["conviction_score"] == pytest.approx(0.7012 * 0.85)


def test_enforce_fcf_basis_in_snapshot_without_research_verdict_sn_style():
    """Stale SN.L snapshots with overlay=false must still honour FCF mismatch notes."""
    enforced = enforce_fcf_basis_in_snapshot(
        {
            "ticker": "SN.L",
            "signal": "strong_buy",
            "adjusted_signal": "strong_buy",
            "fcf_basis_overlay": False,
            "conviction_score": 0.7012,
            "action_note": (
                "Strong Buy — neutral timing | FCF basis mismatch: filing £852M | screen TTM £1059M"
            ),
            "key_metrics": {"FCF": "852000000.0"},
        }
    )
    assert enforced["fcf_basis_overlay"] is True
    assert enforced["adjusted_signal"] == "buy"


def test_enrich_signals_with_fcf_basis_overlay_caps_trn_style_universe_gap(tmp_path: Path):
    """TRN.L-style ~21% filing/screen gap must cap buy in pipeline signals export."""
    signals = pd.DataFrame(
        [
            {
                "ticker": "TRN.L",
                "signal": "buy",
                "conviction_score": 0.5005,
                "free_cashflow": 79_500_000.0,
                "free_cashflow_screen_ttm": 62_500_000.0,
                "fcf_basis_overlay": False,
                "adjusted_signal": "buy",
                "action_note": (
                    "Buy — favourable entry timing | FCF basis mismatch: filing £79.5M | "
                    "screen TTM £62.5M"
                ),
            }
        ]
    )
    model_results = pd.DataFrame(
        [
            {
                "ticker": "TRN.L",
                "model_id": "fcf_yield",
                "model_name": "FCF Yield",
                "passed": True,
                "score": 0.8,
                "reasons": "[]",
                "failed_criteria": "[]",
            }
        ]
    )

    enriched = enrich_signals_with_fcf_basis_overlay(signals, model_results, output_dir=tmp_path)

    assert bool(enriched.iloc[0]["fcf_basis_overlay"]) is True
    assert enriched.iloc[0]["adjusted_signal"] == "hold"
    assert enriched.iloc[0]["conviction_score"] == pytest.approx(0.5005 * 0.85)


def test_load_reports_enforces_trn_style_stale_email_reports_immediately(tmp_path: Path):
    """Publish must enforce TRN.L FCF notes on cached rows without waiting for deferred hooks."""
    import sys

    for module_name in (
        "value_investor.publish",
        "value_investor.publish_cli",
        "value_investor.summary",
    ):
        sys.modules.pop(module_name, None)

    from value_investor.publish import _load_reports
    from value_investor.storage import write_json

    write_json(
        tmp_path / "email_reports.json",
        [
            {
                "ticker": "TRN.L",
                "name": "Trainline plc",
                "signal": "buy",
                "adjusted_signal": "buy",
                "fcf_basis_overlay": False,
                "conviction_score": 0.5005,
                "action_note": (
                    "Buy — favourable entry timing | FCF basis mismatch: filing £79.5M | "
                    "screen TTM £62.5M"
                ),
                "models_passed": 5,
                "model_count": 22,
                "composite_score": 0.5,
                "families_passed": 3,
                "data_quality_score": 0.95,
                "metrics_present": 18,
                "metrics_total": 20,
                "weeks_at_signal": 1,
                "signal_trend": "stable",
                "stability_label": "building",
                "timing_signal": "favourable",
                "timing_score": 0.7,
                "summary": "Buy (5/22 models).",
                "passed_models": [],
                "key_metrics": {},
            }
        ],
    )

    reports, _ = _load_reports(tmp_path)
    trn = next(row for row in reports if row["ticker"] == "TRN.L")
    assert trn["fcf_basis_overlay"] is True
    assert trn["adjusted_signal"] == "hold"
    assert trn["conviction_score"] == pytest.approx(0.5005 * 0.85)


def test_enforce_fcf_basis_in_snapshot_without_research_verdict_trn_style():
    """Stale TRN.L snapshots with overlay=false must still honour FCF mismatch notes."""
    enforced = enforce_fcf_basis_in_snapshot(
        {
            "ticker": "TRN.L",
            "signal": "buy",
            "adjusted_signal": "buy",
            "fcf_basis_overlay": False,
            "conviction_score": 0.5005,
            "action_note": (
                "Buy — favourable entry timing | FCF basis mismatch: filing £79.5M | "
                "screen TTM £62.5M"
            ),
        }
    )
    assert enforced["fcf_basis_overlay"] is True
    assert enforced["adjusted_signal"] == "hold"


def test_enrich_signals_with_fcf_basis_overlay_caps_vty_style_universe_gap(tmp_path: Path):
    """VTY.L-style ~16% filing/screen gap must cap strong_buy in pipeline signals export."""
    signals = pd.DataFrame(
        [
            {
                "ticker": "VTY.L",
                "signal": "strong_buy",
                "conviction_score": 0.6598,
                "free_cashflow": 174_600_000.0,
                "free_cashflow_screen_ttm": 147_400_000.0,
                "fcf_basis_overlay": False,
                "adjusted_signal": "strong_buy",
                "action_note": (
                    "Strong Buy — neutral timing | FCF basis mismatch: filing £174.6M | "
                    "screen TTM £147.4M"
                ),
            }
        ]
    )
    model_results = pd.DataFrame(
        [
            {
                "ticker": "VTY.L",
                "model_id": "fcf_yield",
                "model_name": "FCF Yield",
                "passed": True,
                "score": 0.8,
                "reasons": "[]",
                "failed_criteria": "[]",
            }
        ]
    )

    enriched = enrich_signals_with_fcf_basis_overlay(signals, model_results, output_dir=tmp_path)

    assert bool(enriched.iloc[0]["fcf_basis_overlay"]) is True
    assert enriched.iloc[0]["adjusted_signal"] == "buy"
    assert enriched.iloc[0]["conviction_score"] == pytest.approx(0.6598 * 0.85)


def test_write_screening_snapshot_enforces_vty_style_fcf_note(tmp_path: Path):
    """Persisted snapshots must not ship strong_buy beside an FCF mismatch action note."""
    sources = tmp_path / "research" / "VTY.L" / "sources"
    snapshot = {
        "ticker": "VTY.L",
        "signal": "strong_buy",
        "adjusted_signal": "strong_buy",
        "fcf_basis_overlay": False,
        "conviction_score": 0.6598,
        "action_note": (
            "Strong Buy — neutral timing | FCF basis mismatch: filing £174.6M | screen TTM £147.4M"
        ),
        "fcf": None,
        "key_metrics": {},
    }
    write_screening_snapshot(sources, snapshot)
    written = json.loads((sources / "screening_snapshot.json").read_text(encoding="utf-8"))
    assert written["fcf_basis_overlay"] is True
    assert written["adjusted_signal"] == "buy"
    assert written["conviction_score"] == pytest.approx(0.6598 * 0.85)


@pytest.mark.committed_data
def test_enrich_signals_with_run_history_fcf_action_notes_hik_style_strong_buy(
    tmp_path: Path,
):
    """Run-history export must surface FCF divergence on strong_buy action notes."""
    sources = tmp_path / "research" / "HIK.L" / "sources"
    sources.mkdir(parents=True)
    (sources / "financials_annual.json").write_text(
        json.dumps(
            {
                "ticker": "HIK.L",
                "cash_flow": {
                    "2025": {
                        "Operating Cash Flow": 436_000_000.0,
                        "Capital Expenditure": -317_000_000.0,
                        "Free Cash Flow": 119_000_000.0,
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    signals = pd.DataFrame(
        [
            {
                "ticker": "HIK.L",
                "signal": "strong_buy",
                "action_note": "Strong Buy — neutral timing",
                "free_cashflow": -66_125_000.0,
                "free_cashflow_screen_ttm": -66_125_000.0,
            }
        ]
    )

    enriched = enrich_signals_with_run_history_fcf_action_notes(signals, output_dir=tmp_path)

    note = str(enriched.iloc[0]["action_note"])
    assert "Strong Buy — neutral timing" in note
    assert "FCF basis mismatch" in note
    assert "filing $119M" in note
    assert "screen TTM −$66.1M" in note


def test_enrich_signals_with_run_history_fcf_action_notes_skips_non_strong_buy(
    tmp_path: Path,
):
    """Buy-tier names without strong_buy must not get run-history FCF notes stamped."""
    sources = tmp_path / "research" / "HIK.L" / "sources"
    sources.mkdir(parents=True)
    (sources / "financials_annual.json").write_text(
        json.dumps(
            {
                "ticker": "HIK.L",
                "cash_flow": {
                    "2025": {
                        "Operating Cash Flow": 436_000_000.0,
                        "Capital Expenditure": -317_000_000.0,
                        "Free Cash Flow": 119_000_000.0,
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    signals = pd.DataFrame(
        [
            {
                "ticker": "HIK.L",
                "signal": "buy",
                "action_note": "Buy — neutral timing",
                "free_cashflow": -66_125_000.0,
                "free_cashflow_screen_ttm": -66_125_000.0,
            }
        ]
    )

    enriched = enrich_signals_with_run_history_fcf_action_notes(signals, output_dir=tmp_path)

    assert enriched.iloc[0]["action_note"] == "Buy — neutral timing"


def test_enrich_signals_with_run_history_persists_fcf_flags_for_buy_tier(
    tmp_path: Path,
):
    """Buy-tier run history must carry divergence flags without stamping action notes."""
    sources = tmp_path / "research" / "MEGP.L" / "sources"
    filings_dir = sources / "filings" / "bodies"
    filings_dir.mkdir(parents=True)
    annual_body = filings_dir / "annual.txt"
    annual_body.write_text(
        "Cash generated from operations £115.5m while net cash generated from operating "
        "activities was £90.8m.",
        encoding="utf-8",
    )
    (sources / "filings" / "filings_index.json").write_text(
        json.dumps(
            {
                "filings": [
                    {
                        "id": "annual",
                        "period": "annual",
                        "has_body": True,
                        "body_path": str(annual_body),
                        "published_at": "2026-03-23",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    financials = {
        "cash_flow": {
            "2025": {
                "Operating Cash Flow": 90_762_000.0,
                "Capital Expenditure": -65_609_000.0,
                "Free Cash Flow": 25_153_000.0,
                "Cash Dividends Paid": -29_769_000.0,
            }
        }
    }
    (sources / "financials_annual.json").write_text(json.dumps(financials), encoding="utf-8")

    signals = pd.DataFrame(
        [
            {
                "ticker": "MEGP.L",
                "signal": "buy",
                "action_note": "Buy — neutral timing",
                "free_cashflow": 25_153_000.0,
                "free_cashflow_screen_ttm": 15_565_750.0,
            }
        ]
    )

    enriched = enrich_signals_with_run_history_fcf_action_notes(signals, output_dir=tmp_path)
    row = enriched.iloc[0]

    assert row["action_note"] == "Buy — neutral timing"
    assert row["fcf_definition_divergence"] is True
    assert row["fcf_divergence_flagged"] is True
    assert row["fcf_dividend_coverage"]["statutory_ocf_minus_capex"]["ratio"] == pytest.approx(
        25_153_000.0 / 29_769_000.0
    )


@pytest.mark.committed_data
def test_save_run_snapshot_strong_buy_carries_fcf_divergence_action_note(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from value_investor.backtest import load_run_snapshots
    from value_investor.scoring.snapshot import save_run_snapshot

    sources = tmp_path / "research" / "HIK.L" / "sources"
    sources.mkdir(parents=True)
    (sources / "financials_annual.json").write_text(
        json.dumps(
            {
                "ticker": "HIK.L",
                "cash_flow": {
                    "2025": {
                        "Operating Cash Flow": 436_000_000.0,
                        "Capital Expenditure": -317_000_000.0,
                        "Free Cash Flow": 119_000_000.0,
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "value_investor.backtest.snapshot_prices",
        lambda tickers: {ticker: 10.0 for ticker in tickers} | {"^FTSE": 8000.0},
    )
    signals = pd.DataFrame(
        [
            {
                "ticker": "HIK.L",
                "signal": "strong_buy",
                "conviction_score": 0.8,
                "data_quality_score": 0.9,
                "action_note": "Strong Buy — neutral timing",
                "free_cashflow": -66_125_000.0,
                "free_cashflow_screen_ttm": -66_125_000.0,
            }
        ]
    )
    stamped = enrich_signals_with_run_history_fcf_action_notes(signals, output_dir=tmp_path)
    save_run_snapshot(
        tmp_path,
        run_at=datetime(2026, 9, 13, tzinfo=UTC),
        signals=stamped,
    )

    row = load_run_snapshots(tmp_path)[0].signals[0]
    assert "FCF basis mismatch" in row["action_note"]
    assert "filing $119M" in row["action_note"]


def test_save_run_snapshot_persists_labelled_dual_coverage(tmp_path: Path, monkeypatch):
    from value_investor.backtest import load_run_snapshots
    from value_investor.scoring.snapshot import save_run_snapshot

    monkeypatch.setattr(
        "value_investor.backtest.snapshot_prices",
        lambda tickers: {ticker: 10.0 for ticker in tickers} | {"^FTSE": 8000.0},
    )
    labelled = {
        "statutory_ocf_minus_capex": {"label": "Statutory OCF−CapEx", "ratio": 0.84},
        "management_cash_generated_minus_capex": {
            "label": "Management cash-generated−CapEx",
            "ratio": 1.68,
        },
    }
    signals = pd.DataFrame(
        [
            {
                "ticker": "MEGP.L",
                "signal": "buy",
                "conviction_score": 0.7,
                "data_quality_score": 0.9,
                "fcf_definition_divergence": True,
                "fcf_divergence_flagged": True,
                "fcf_dividend_coverage": labelled,
            }
        ]
    )
    save_run_snapshot(
        tmp_path,
        run_at=datetime(2026, 9, 14, tzinfo=UTC),
        signals=signals,
    )

    row = load_run_snapshots(tmp_path)[0].signals[0]
    assert row["fcf_definition_divergence"] is True
    assert row["fcf_divergence_flagged"] is True
    assert row["fcf_dividend_coverage"]["statutory_ocf_minus_capex"]["ratio"] == pytest.approx(0.84)


def test_enrich_signals_with_fcf_three_way_conviction_overlay_itv_style(tmp_path: Path):
    sources = tmp_path / "research" / "ITV.L" / "sources"
    filings = sources / "filings" / "bodies"
    filings.mkdir(parents=True)
    financials = {
        "ticker": "ITV.L",
        "cash_flow": {
            "2025": {
                "Operating Cash Flow": 202_000_000.0,
                "Capital Expenditure": -54_000_000.0,
                "Free Cash Flow": 148_000_000.0,
            }
        },
    }
    (sources / "financials_annual.json").write_text(json.dumps(financials), encoding="utf-8")
    (filings / "fy_results.txt").write_text(
        "Group adjusted free cash flow of £187.0m\nProfit to cash ratio 65% 83%\n",
        encoding="utf-8",
    )
    (sources / "filings" / "filings_index.json").write_text(
        json.dumps(
            {
                "filings": [
                    {
                        "period": "annual",
                        "has_body": True,
                        "body_path": str(filings / "fy_results.txt"),
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    signals = pd.DataFrame(
        [
            {
                "ticker": "ITV.L",
                "signal": "buy",
                "conviction_score": 0.8,
                "free_cashflow": 148_000_000.0,
                "free_cashflow_screen_ttm": 280_000_000.0,
            }
        ]
    )

    enriched = enrich_signals_with_fcf_three_way_conviction_overlay(signals, output_dir=tmp_path)

    row = enriched.iloc[0]
    assert bool(row["fcf_three_way_conviction_overlay"]) is True
    assert row["profit_to_cash_yoy_decline_pp"] == pytest.approx(18.0)
    assert row["conviction_score"] == pytest.approx(0.8 * 0.85)


def test_honour_fcf_action_notes_on_signals_caps_vty_style_stale_row():
    """Pipeline export must honour persisted FCF mismatch notes when overlay flag is stale."""
    note = (
        "Strong Buy — neutral timing | FCF basis mismatch: filing £174.6M | "
        "screen TTM £147.4M | Earnings growth basis divergence >300 bps: "
        "statutory 91.8% vs filing core 85.2%"
    )
    signals = pd.DataFrame(
        [
            {
                "ticker": "VTY.L",
                "signal": "strong_buy",
                "adjusted_signal": "strong_buy",
                "conviction_score": 0.6598,
                "fcf_basis_overlay": False,
                "action_note": note,
            }
        ]
    )

    honoured = honour_fcf_action_notes_on_signals(signals)

    assert bool(honoured.iloc[0]["fcf_basis_overlay"]) is True
    assert honoured.iloc[0]["adjusted_signal"] == "buy"
    assert honoured.iloc[0]["conviction_score"] == pytest.approx(0.6598 * 0.85)


def test_enforce_fcf_basis_in_snapshot_without_research_verdict_vty_style():
    """Stale VTY.L snapshots with overlay=false must still honour FCF mismatch notes."""
    enforced = enforce_fcf_basis_in_snapshot(
        {
            "ticker": "VTY.L",
            "signal": "strong_buy",
            "adjusted_signal": "strong_buy",
            "fcf_basis_overlay": False,
            "conviction_score": 0.6598,
            "action_note": (
                "Strong Buy — neutral timing | FCF basis mismatch: filing £174.6M | "
                "screen TTM £147.4M"
            ),
        }
    )
    assert enforced["fcf_basis_overlay"] is True
    assert enforced["adjusted_signal"] == "buy"


def test_parse_adjusted_eps_growth_pct_from_ir_prose():
    assert parse_adjusted_eps_growth_pct("Adjusted EPS increased by 16% to 9.9p") == pytest.approx(
        0.16
    )


def test_parse_adjusted_eps_growth_pct_handles_filing_decline_prose():
    body = "Adjusted EPS \n8.5p\ndown 11% vs. 2024\nAdjusted EPS 8.5p 9.6p (11)\n"
    assert parse_adjusted_eps_growth_pct(body) == pytest.approx(-0.11)


@pytest.mark.committed_data
def test_enrich_universe_with_filing_metrics_flags_itv_like_adjusted_eps_divergence(
    tmp_path: Path,
):
    """Latest interim filing -11% vs stale screen +23% on adjusted_eps_growth_pct."""
    sources = tmp_path / "research" / "ITV.L" / "sources"
    filings = sources / "filings" / "bodies"
    filings.mkdir(parents=True)
    repurchase = filings / "repurchase.txt"
    repurchase.write_text(
        "ITV plc share repurchase programme to reduce share capital.",
        encoding="utf-8",
    )
    interim = filings / "interim.txt"
    interim.write_text(
        "Adjusted EPS \n8.5p\ndown 11% vs. 2024\nAdjusted EPS 8.5p 9.6p (11)\n",
        encoding="utf-8",
    )
    (sources / "filings" / "filings_index.json").write_text(
        json.dumps(
            {
                "filings": [
                    {
                        "id": "repurchase",
                        "period": "annual",
                        "published_at": "2026-07-31T06:14:09+00:00",
                        "has_body": True,
                        "body_path": str(repurchase),
                    },
                    {
                        "id": "interim",
                        "period": "interim",
                        "published_at": "2026-07-31T00:00:00+00:00",
                        "has_body": True,
                        "body_path": str(interim),
                    },
                ]
            }
        ),
        encoding="utf-8",
    )

    universe = pd.DataFrame(
        [
            {
                "ticker": "ITV.L",
                "name": "ITV plc",
                "adjusted_eps_growth_pct": 0.23,
                "earnings_growth": 0.23,
            }
        ]
    )
    enriched = enrich_universe_with_filing_metrics(universe, tmp_path)
    row = enriched.iloc[0]

    assert row["filing_latest_adjusted_eps_growth_pct"] == pytest.approx(-0.11)
    assert row["adjusted_eps_growth_screen_pct"] == pytest.approx(0.23)
    assert row["adjusted_eps_growth_pct"] == pytest.approx(-0.11)
    assert bool(row["adjusted_eps_filing_screen_divergence_warning"]) is True


@pytest.mark.committed_data
def test_enrich_universe_with_filing_metrics_extracts_adjusted_eps_growth(tmp_path: Path):
    sources = tmp_path / "research" / "FGP.L" / "sources"
    filings = sources / "filings" / "bodies"
    filings.mkdir(parents=True)
    body_path = filings / "annual.txt"
    body_path.write_text("Adjusted EPS +16% to 19.4p", encoding="utf-8")
    (sources / "filings" / "filings_index.json").write_text(
        json.dumps(
            {
                "filings": [
                    {
                        "id": "annual",
                        "period": "annual",
                        "has_body": True,
                        "body_path": str(body_path),
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    universe = pd.DataFrame([{"ticker": "FGP.L", "name": "FirstGroup plc"}])
    enriched = enrich_universe_with_filing_metrics(universe, tmp_path)
    row = enriched.iloc[0]

    assert row["adjusted_eps_growth_pct"] == pytest.approx(0.16)


def test_enrich_signals_with_earnings_basis_overlay_caps_fgp_like_profile():
    signals = pd.DataFrame(
        [
            {
                "ticker": "FGP.L",
                "name": "FirstGroup plc",
                "sector": "Industrials",
                "signal": "strong_buy",
                "conviction_score": 0.6,
                "earnings_growth": -0.059,
                "basic_eps_growth_pct": 0.005,
                "adjusted_eps_growth_pct": 0.16,
            }
        ]
    )
    model_results = pd.DataFrame(
        [
            {
                "ticker": "FGP.L",
                "model_id": "neff_pegy",
                "model_name": "Neff PEGY",
                "passed": True,
                "score": 0.85,
                "reasons": "['PEGY=0.72']",
                "failed_criteria": "[]",
            }
        ]
    )

    enriched = enrich_signals_with_earnings_basis_overlay(signals, model_results)

    assert enriched.iloc[0]["signal"] == "strong_buy"
    assert bool(enriched.iloc[0]["earnings_basis_overlay"]) is False
    assert enriched.iloc[0]["adjusted_signal"] == "strong_buy"
    assert enriched.iloc[0]["conviction_score"] == pytest.approx(0.6)


def test_enrich_signals_with_earnings_basis_overlay_falls_back_to_yahoo_without_basic_eps():
    signals = pd.DataFrame(
        [
            {
                "ticker": "FGP.L",
                "signal": "strong_buy",
                "conviction_score": 0.6,
                "earnings_growth": -0.059,
                "adjusted_eps_growth_pct": 0.16,
            }
        ]
    )
    model_results = pd.DataFrame(
        [
            {
                "ticker": "FGP.L",
                "model_id": "neff_pegy",
                "model_name": "Neff PEGY",
                "passed": True,
                "score": 0.85,
                "reasons": "[]",
                "failed_criteria": "[]",
            }
        ]
    )

    enriched = enrich_signals_with_earnings_basis_overlay(signals, model_results)

    assert bool(enriched.iloc[0]["earnings_basis_overlay"]) is True
    assert enriched.iloc[0]["adjusted_signal"] == "buy"
    assert enriched.iloc[0]["conviction_score"] == pytest.approx(0.51)


def test_enrich_signals_with_earnings_growth_overlay_exports_provenance_columns():
    signals = pd.DataFrame(
        [
            {
                "ticker": "MEGP.L",
                "trailing_pe": 12.0,
                "earnings_growth": -0.039,
                "earnings_growth_screen_ttm": -0.039,
                "basic_eps_growth_pct": 0.045,
                "diluted_eps_growth_pct": 0.044,
            }
        ]
    )
    enriched = enrich_signals_with_earnings_growth_overlay(signals)
    row = enriched.iloc[0]
    assert row["earnings_growth_pct_source"] == "yahoo_screen_ttm"
    assert row["statutory_earnings_growth_source"] == "filing_basic_eps"
    assert row["earnings_growth_screen_ttm_pct"] == pytest.approx(-0.039)
    assert row["diluted_eps_growth_pct"] == pytest.approx(0.044)


def test_enrich_signals_with_earnings_growth_overlay_exports_lynch_peg_and_bps_warning():
    signals = pd.DataFrame(
        [
            {
                "ticker": "HIK.L",
                "signal": "strong_buy",
                "trailing_pe": 11.6,
                "earnings_growth": 0.045,
                "basic_eps_growth_pct": 0.004,
                "adjusted_eps_growth_pct": 0.045,
            }
        ]
    )

    enriched = enrich_signals_with_earnings_growth_overlay(signals)

    assert bool(enriched.iloc[0]["earnings_growth_bps_divergence_warning"]) is True
    assert enriched.iloc[0]["lynch_peg_model"] == pytest.approx(11.6 / (0.045 * 100))
    assert enriched.iloc[0]["lynch_peg_statutory"] == pytest.approx(11.6 / (0.004 * 100))


def test_resolve_transition_key_hold_to_buy_and_unchanged():
    assert resolve_transition_key("hold", "buy") == "hold->buy"
    assert resolve_transition_key("buy", "buy") == "signal_unchanged"
    assert resolve_transition_key(None, "buy") == "new"


def test_enrich_signals_with_conviction_timing_overlay_downweights_hold_to_buy():
    run_at = datetime(2026, 9, 3, 10, 0, 0, tzinfo=UTC)
    history = pd.DataFrame(
        [
            {
                "run_at": "2026-08-27T10:00:00+00:00",
                "ticker": "ABC.L",
                "signal": "hold",
                "signal_rank": 2,
                "conviction_score": 0.2,
                "data_quality_score": 1.0,
            }
        ]
    )
    signals = pd.DataFrame(
        [
            {
                "ticker": "ABC.L",
                "signal": "buy",
                "conviction_score": 0.4,
                "timing_signal": "accumulate",
            }
        ]
    )

    enriched = enrich_signals_with_conviction_timing_overlay(
        signals,
        history,
        run_at=run_at,
    )
    row = enriched.iloc[0]

    assert row["transition_key"] == "hold->buy"
    assert bool(row["conviction_timing_overlay"]) is True
    assert row["conviction_timing_overlay_score"] == pytest.approx(0.3)
    assert row["conviction_timing_overlay_timing"] == "wait"
    assert row["conviction_score"] == pytest.approx(0.4)


def test_enrich_signals_with_conviction_timing_overlay_unchanged_buy_tier():
    run_at = datetime(2026, 9, 3, 10, 0, 0, tzinfo=UTC)
    history = pd.DataFrame(
        [
            {
                "run_at": "2026-08-27T10:00:00+00:00",
                "ticker": "ABC.L",
                "signal": "buy",
                "signal_rank": 3,
                "conviction_score": 0.35,
                "data_quality_score": 1.0,
            }
        ]
    )
    signals = pd.DataFrame(
        [
            {
                "ticker": "ABC.L",
                "signal": "buy",
                "conviction_score": 0.35,
                "timing_signal": "accumulate",
            }
        ]
    )

    enriched = enrich_signals_with_conviction_timing_overlay(
        signals,
        history,
        run_at=run_at,
    )
    row = enriched.iloc[0]

    assert row["transition_key"] == "signal_unchanged"
    assert bool(row["conviction_timing_overlay"]) is True
    assert row["conviction_timing_overlay_score"] == pytest.approx(0.315)
    assert row["conviction_timing_overlay_timing"] == "wait"


def test_build_conviction_timing_overlay_does_not_flag_improving_non_weak_key():
    overlay = build_conviction_timing_overlay(
        {"signal": "strong_buy", "conviction_score": 0.6, "timing_signal": "neutral"},
        prior_signal="buy",
    )
    assert overlay["transition_key"] == "buy->strong_buy"
    assert overlay["conviction_timing_overlay"] is False


def _quality_model_results(ticker: str, *, scores: dict[str, float]) -> pd.DataFrame:
    rows = [
        {
            "ticker": ticker,
            "model_id": model_id,
            "model_name": model_id,
            "passed": score >= 0.55,
            "score": score,
        }
        for model_id, score in scores.items()
    ]
    return pd.DataFrame(rows)


def test_enrich_signals_with_quality_family_avoid_gate_flags_aal_pattern():
    signals = pd.DataFrame(
        [
            {
                "ticker": "AAL.L",
                "signal": "avoid",
                "conviction_score": 0.0633,
                "passed_families": "cheapness,risk",
            }
        ]
    )
    model_results = _quality_model_results(
        "AAL.L",
        scores={
            "quality_value": 0.2,
            "buffett_quality": 0.15,
            "economic_moat": 0.1,
            "piotroski_f": 0.25,
        },
    )

    enriched = enrich_signals_with_quality_family_avoid_gate(signals, model_results)
    row = enriched.iloc[0]

    assert bool(row["quality_family_failed"]) is True
    assert bool(row["quality_family_avoid_gate"]) is True
    assert row["quality_family_avoid_gate_action"] == "cohort_watch"
    assert row["quality_family_avoid_gate_observe_signal"] == "avoid"
    assert bool(row["quality_family_avoid_gate_would_block_upgrade"]) is False
    assert row["quality_family_composite_score"] == pytest.approx(0.175)
    assert "quality" in row["co_failed_families"]
    assert row["signal"] == "avoid"


def test_enrich_signals_with_quality_family_avoid_gate_blocks_high_conviction():
    signals = pd.DataFrame(
        [
            {
                "ticker": "AV.L",
                "signal": "avoid",
                "conviction_score": 0.38,
                "passed_families": "cheapness,risk",
            }
        ]
    )
    model_results = _quality_model_results(
        "AV.L",
        scores={
            "quality_value": 0.3,
            "buffett_quality": 0.2,
            "economic_moat": 0.1,
            "piotroski_f": 0.4,
        },
    )

    enriched = enrich_signals_with_quality_family_avoid_gate(signals, model_results)
    row = enriched.iloc[0]

    assert bool(row["quality_family_avoid_gate"]) is True
    assert row["quality_family_avoid_gate_action"] == "block_upgrade"
    assert bool(row["quality_family_avoid_gate_would_block_upgrade"]) is True


def test_enrich_signals_with_quality_family_avoid_gate_skips_quality_pass():
    signals = pd.DataFrame(
        [
            {
                "ticker": "FGP.L",
                "signal": "avoid",
                "conviction_score": 0.4,
                "passed_families": "cheapness,quality,dividend,garp,risk",
            }
        ]
    )
    model_results = _quality_model_results(
        "FGP.L",
        scores={
            "quality_value": 0.8,
            "buffett_quality": 0.75,
            "economic_moat": 0.7,
            "piotroski_f": 0.85,
        },
    )

    enriched = enrich_signals_with_quality_family_avoid_gate(signals, model_results)
    row = enriched.iloc[0]

    assert bool(row["quality_family_avoid_gate"]) is False


def test_build_quality_family_avoid_gate_overlay_does_not_flag_hold_tier():
    overlay = build_quality_family_avoid_gate_overlay(
        {"signal": "hold", "conviction_score": 0.2, "passed_families": "cheapness,risk"},
        quality_composite_score=0.2,
    )
    assert overlay["quality_family_avoid_gate"] is False


def _fgp_style_research_tree(tmp_path: Path) -> None:
    sources = tmp_path / "research" / "FGP.L" / "sources"
    filings = sources / "filings" / "bodies"
    filings.mkdir(parents=True)
    financials = {
        "ticker": "FGP.L",
        "cash_flow": {
            "2026": {
                "Operating Cash Flow": 615_600_000.0,
                "Capital Expenditure": -253_000_000.0,
                "Free Cash Flow": 362_600_000.0,
            }
        },
        "income_statement": {
            "2026": {"Basic EPS": 0.214},
            "2025": {"Basic EPS": 0.213},
        },
    }
    (sources / "financials_annual.json").write_text(json.dumps(financials), encoding="utf-8")
    (filings / "ir_results.txt").write_text(
        "Free Cash Flow of £113.5m before acquisitions and returns",
        encoding="utf-8",
    )
    (sources / "filings" / "filings_index.json").write_text(
        json.dumps(
            {
                "filings": [
                    {
                        "period": "annual",
                        "has_body": True,
                        "body_path": str(filings / "ir_results.txt"),
                    }
                ]
            }
        ),
        encoding="utf-8",
    )


def test_suppress_fcf_yield_dependent_models_megp_style_reconciliation():
    """Filing vs screen TTM gap caps fcf_yield, composite_value, and quality_value passes."""
    from unittest.mock import patch

    universe = pd.DataFrame(
        [
            {
                "ticker": "MEGP.L",
                "free_cashflow": 25_153_000.0,
                "free_cashflow_screen_ttm": 15_565_750.0,
                "market_cap": 800_000_000.0,
            }
        ]
    )
    model_results = pd.DataFrame(
        [
            {
                "ticker": "MEGP.L",
                "model_id": model_id,
                "model_name": model_id,
                "passed": True,
                "score": 0.8,
                "reasons": "[]",
                "failed_criteria": "[]",
            }
            for model_id in ("fcf_yield", "composite_value", "quality_value")
        ]
    )
    bundle = {
        "filing_aligned": 25_153_000.0,
        "screen_ttm": 15_565_750.0,
        "currency": "GBP",
        "divergence_flagged": False,
    }
    with patch(
        "value_investor.scoring.fcf.reconcile_fcf_for_ticker",
        return_value=bundle,
    ):
        suppressed = suppress_fcf_yield_passes(model_results, universe, output_dir=None)
    for model_id in ("fcf_yield", "composite_value", "quality_value"):
        row = suppressed.loc[suppressed["model_id"] == model_id].iloc[0]
        assert bool(row["passed"]) is False
        assert "FCF basis reconciliation" in str(row["failed_criteria"])


def test_fcf_yield_pass_suppressed_when_divergence_exceeds_company_tolerance():
    assert (
        fcf_within_company_tolerance(
            362_600_000.0,
            113_500_000.0,
            company_adjusted_currency="GBP",
        )
        is False
    )
    assert (
        fcf_yield_pass_suppressed(
            divergence_flagged=True,
            canonical=362_600_000.0,
            company_adjusted=113_500_000.0,
            company_adjusted_currency="GBP",
        )
        is True
    )
    assert (
        fcf_yield_pass_suppressed(
            divergence_flagged=True,
            canonical=120_000_000.0,
            company_adjusted=113_500_000.0,
            company_adjusted_currency="GBP",
        )
        is False
    )


def test_fcf_yield_pass_suppressed_on_jd_style_universe_divergence():
    """462m company KPI vs 830m screen vs 956m Yahoo must fail-closed without 50% pair."""
    assert fcf_yield_pass_suppressed(
        divergence_flagged=False,
        fcf_divergence_flagged=True,
        fcf_definition_divergence=True,
        canonical=830_000_000.0,
        company_adjusted=462_000_000.0,
        company_adjusted_currency="GBP",
        filing_currency="GBP",
    )


def test_fcf_yield_pass_suppressed_fgp_style_company_adj_vs_filing_without_flags():
    """£73.8m company KPI vs £362.6m filing must fail-closed even when divergence flags are false."""
    filing = 362_600_000.0
    company = 73_800_000.0
    assert fcf_yield_pass_suppressed(
        divergence_flagged=False,
        fcf_divergence_flagged=False,
        fcf_definition_divergence=False,
        canonical=company,
        company_adjusted=company,
        company_adjusted_currency="GBP",
        filing_currency="GBP",
        filing_aligned=filing,
        screen_ttm=filing,
    )
    from value_investor.scoring.fcf import high_dividend_yield_pass_suppressed

    assert high_dividend_yield_pass_suppressed(
        filing_aligned=filing,
        screen_ttm=filing,
        company_adjusted=company,
        filing_currency="GBP",
        company_adjusted_currency="GBP",
        fcf_definition_divergence=False,
    )


def test_fcf_yield_pass_suppressed_on_sbry_style_three_way_bases():
    """574m retail vs 923m Yahoo vs 645m screen must fail-closed even when canonical=retail."""
    assert fcf_yield_pass_suppressed(
        divergence_flagged=False,
        fcf_divergence_flagged=True,
        fcf_definition_divergence=True,
        canonical=574_000_000.0,
        company_adjusted=574_000_000.0,
        company_adjusted_currency="GBP",
        filing_currency="GBP",
        filing_aligned=923_000_000.0,
        screen_ttm=645_000_000.0,
    )


def _sbry_three_way_research_sources(tmp_path: Path) -> None:
    sources = tmp_path / "research" / "SBRY.L" / "sources"
    filings = sources / "filings" / "bodies"
    filings.mkdir(parents=True)
    body_path = filings / "annual.txt"
    body_path.write_text("Retail free cash flow of £574m in the year", encoding="utf-8")
    (sources / "financials_annual.json").write_text(
        json.dumps(
            {
                "ticker": "SBRY.L",
                "cash_flow": {
                    "2026": {
                        "Operating Cash Flow": 1_100_000_000.0,
                        "Capital Expenditure": -177_000_000.0,
                        "Free Cash Flow": 923_000_000.0,
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    (sources / "filings" / "filings_index.json").write_text(
        json.dumps(
            {
                "filings": [
                    {
                        "period": "annual",
                        "has_body": True,
                        "body_path": str(body_path),
                    }
                ]
            }
        ),
        encoding="utf-8",
    )


def test_suppress_fcf_yield_sbry_style_three_way_bases(tmp_path: Path):
    _sbry_three_way_research_sources(tmp_path)
    universe = pd.DataFrame(
        [
            {
                "ticker": "SBRY.L",
                "free_cashflow": 645_000_000.0,
                "free_cashflow_screen_ttm": 645_000_000.0,
                "market_cap": 7_330_000_000.0,
                "dividend_yield": 0.041,
            }
        ]
    )
    universe = enrich_universe_with_canonical_fcf(universe, tmp_path)
    universe = enrich_universe_with_filing_metrics(universe, tmp_path)
    assert universe.iloc[0]["fcf_definition_divergence"] is True

    model_results = evaluate_universe(universe, models=[FCFYieldModel()])
    assert bool(model_results.loc[model_results["model_id"] == "fcf_yield", "passed"].iloc[0])
    model_results = pd.concat(
        [
            model_results,
            pd.DataFrame(
                [
                    {
                        "ticker": "SBRY.L",
                        "model_id": "high_dividend",
                        "model_name": "High Dividend Yield",
                        "passed": True,
                        "score": 0.8,
                        "reasons": "[]",
                        "failed_criteria": "[]",
                    }
                ]
            ),
        ],
        ignore_index=True,
    )

    model_results = suppress_fcf_yield_passes(model_results, universe, output_dir=tmp_path)
    fcf_yield = model_results.loc[model_results["model_id"] == "fcf_yield"].iloc[0]
    assert bool(fcf_yield["passed"]) is False
    assert "FCF basis reconciliation" in str(fcf_yield["failed_criteria"])

    model_results = suppress_high_dividend_yield_passes(
        model_results,
        universe,
        output_dir=tmp_path,
    )
    high_div = model_results.loc[model_results["model_id"] == "high_dividend"].iloc[0]
    assert bool(high_div["passed"]) is False
    assert "Dividend yield suppressed" in str(high_div["failed_criteria"])


def test_high_dividend_pass_suppressed_on_bt_style_two_way_fcf():
    """Yahoo/filing ~£1861m vs screen TTM £1200.4m must fail-closed without company KPI."""
    from value_investor.scoring.fcf import high_dividend_yield_pass_suppressed

    assert high_dividend_yield_pass_suppressed(
        filing_aligned=1_861_000_000.0,
        screen_ttm=1_200_400_000.0,
        company_adjusted=None,
        filing_currency="GBP",
        fcf_definition_divergence=False,
    )


def _bt_two_way_research_sources(tmp_path: Path) -> None:
    sources = tmp_path / "research" / "BT-A.L" / "sources"
    sources.mkdir(parents=True)
    (sources / "financials_annual.json").write_text(
        json.dumps(
            {
                "ticker": "BT-A.L",
                "quarterly_cashflow": {},
                "cash_flow": {
                    "2026": {
                        "Operating Cash Flow": 2_500_000_000.0,
                        "Capital Expenditure": -638_000_000.0,
                        "Free Cash Flow": 1_861_000_000.0,
                    }
                },
            }
        ),
        encoding="utf-8",
    )


def test_suppress_high_dividend_bt_style_two_way_fcf(tmp_path: Path):
    _bt_two_way_research_sources(tmp_path)
    universe = pd.DataFrame(
        [
            {
                "ticker": "BT-A.L",
                "free_cashflow": 1_200_400_000.0,
                "free_cashflow_screen_ttm": 1_200_400_000.0,
                "market_cap": 12_900_000_000.0,
                "dividend_yield": 0.04,
            }
        ]
    )
    universe = enrich_universe_with_canonical_fcf(universe, tmp_path)
    universe = enrich_universe_with_filing_metrics(universe, tmp_path)
    assert universe.iloc[0]["fcf_definition_divergence"] is True

    model_results = pd.DataFrame(
        [
            {
                "ticker": "BT-A.L",
                "model_id": "high_dividend",
                "model_name": "High Dividend Yield",
                "passed": True,
                "score": 0.8,
                "reasons": "[]",
                "failed_criteria": "[]",
            }
        ]
    )
    model_results = suppress_high_dividend_yield_passes(
        model_results,
        universe,
        output_dir=tmp_path,
    )
    high_div = model_results.iloc[0]
    assert bool(high_div["passed"]) is False
    assert "Dividend yield suppressed" in str(high_div["failed_criteria"])


def test_suppress_fcf_yield_jd_style_three_way_bases(tmp_path: Path):
    sources = tmp_path / "research" / "JD.L" / "sources"
    filings = sources / "filings" / "bodies"
    filings.mkdir(parents=True)
    body_path = filings / "fy2025_results.txt"
    body_path.write_text(
        "Group free cash flow of £462.0m in the period.",
        encoding="utf-8",
    )
    (sources / "financials_annual.json").write_text(
        json.dumps(
            {
                "ticker": "JD.L",
                "quarterly_cashflow": {},
                "cash_flow": {
                    "2025": {
                        "Operating Cash Flow": 1_200_000_000.0,
                        "Capital Expenditure": -370_000_000.0,
                        "Free Cash Flow": 830_000_000.0,
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    (sources / "filings" / "filings_index.json").write_text(
        json.dumps(
            {
                "filings": [
                    {
                        "period": "annual",
                        "published_at": "2025-04-01T08:00:00Z",
                        "has_body": True,
                        "body_path": str(body_path),
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    universe = pd.DataFrame(
        [
            {
                "ticker": "JD.L",
                "free_cashflow": 956_000_000.0,
                "free_cashflow_screen_ttm": 956_000_000.0,
                "market_cap": 4_460_000_000.0,
            }
        ]
    )
    universe = enrich_universe_with_canonical_fcf(universe, tmp_path)
    universe = enrich_universe_with_filing_metrics(universe, tmp_path)
    assert universe.iloc[0]["fcf_definition_divergence"] is True

    model_results = evaluate_universe(universe, models=[FCFYieldModel()])
    fcf_yield_before = model_results.loc[model_results["model_id"] == "fcf_yield", "passed"].iloc[0]
    assert bool(fcf_yield_before) is True

    model_results = suppress_fcf_yield_passes(model_results, universe, output_dir=tmp_path)
    fcf_yield = model_results.loc[model_results["model_id"] == "fcf_yield"].iloc[0]
    assert bool(fcf_yield["passed"]) is False
    assert "FCF basis reconciliation" in str(fcf_yield["failed_criteria"])


def test_extract_cashflow_metrics_use_ocf_capex_for_prior_year():
    financials = {
        "cash_flow": {
            "2026": {
                "Operating Cash Flow": 615_600_000.0,
                "Capital Expenditure": -253_000_000.0,
                "Free Cash Flow": 999_000_000.0,
            },
            "2025": {
                "Operating Cash Flow": 754_200_000.0,
                "Capital Expenditure": -156_400_000.0,
                "Free Cash Flow": 999_000_000.0,
            },
        }
    }
    metrics = extract_cashflow_metrics_from_annual_financials(financials)
    assert metrics["free_cashflow"] == pytest.approx(362_600_000.0)
    assert metrics["free_cashflow_prev"] == pytest.approx(597_800_000.0)


def test_enrich_universe_with_filing_metrics_extracts_basic_eps_growth(tmp_path: Path):
    _fgp_style_research_tree(tmp_path)
    universe = pd.DataFrame([{"ticker": "FGP.L", "name": "FirstGroup plc"}])
    enriched = enrich_universe_with_filing_metrics(universe, tmp_path)
    row = enriched.iloc[0]
    assert row["basic_eps"] == pytest.approx(0.214)
    assert row["basic_eps_prev"] == pytest.approx(0.213)
    assert row["basic_eps_growth_pct"] == pytest.approx(0.00469483568, rel=1e-4)


def test_enrich_universe_with_filing_metrics_extracts_diluted_eps_growth(tmp_path: Path):
    sources = tmp_path / "research" / "TST.L" / "sources"
    sources.mkdir(parents=True)
    (sources / "financials_annual.json").write_text(
        json.dumps(
            {
                "ticker": "TST.L",
                "income_statement": {
                    "2025": {"Basic EPS": 1.0, "Diluted EPS": 0.98},
                    "2024": {"Basic EPS": 0.9, "Diluted EPS": 0.88},
                },
            }
        ),
        encoding="utf-8",
    )
    universe = pd.DataFrame([{"ticker": "TST.L", "name": "Test plc"}])
    enriched = enrich_universe_with_filing_metrics(universe, tmp_path)
    row = enriched.iloc[0]
    assert row["diluted_eps_growth_pct"] == pytest.approx(0.98 / 0.88 - 1.0, rel=1e-4)


def test_enrich_universe_with_canonical_fcf_prefers_filing_when_yahoo_quarterly_empty(
    tmp_path: Path,
):
    """UK half-year reporters: canonical FCF must not stay on unverified Yahoo TTM."""
    sources = tmp_path / "research" / "ZZMG.L" / "sources"
    sources.mkdir(parents=True)
    (sources / "financials_annual.json").write_text(
        json.dumps(
            {
                "ticker": "ZZMG.L",
                "quarterly_cashflow": {},
                "cash_flow": {
                    "2025": {
                        "Operating Cash Flow": 210_000_000.0,
                        "Capital Expenditure": -39_300_000.0,
                        "Free Cash Flow": 170_700_000.0,
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    universe = pd.DataFrame([{"ticker": "ZZMG.L", "free_cashflow": 141_500_000.0}])
    enriched = enrich_universe_with_canonical_fcf(universe, tmp_path)
    row = enriched.iloc[0]
    assert row["free_cashflow_screen_ttm"] == pytest.approx(141_500_000.0)
    assert row["free_cashflow"] == pytest.approx(170_700_000.0)

    bundle = reconcile_fcf_for_ticker(
        "ZZMG.L",
        screen_ttm=141_500_000.0,
        output_dir=tmp_path,
    )
    assert bundle["screen_ttm_unverified"] is True
    assert bundle["policy_basis"] == "filing_aligned"


def test_enrich_universe_with_canonical_fcf_uses_filing_when_screen_company_diverge(
    tmp_path: Path,
):
    """FGP-style: filing pairs with screen TTM while company-adjusted is the outlier."""
    _fgp_style_research_tree(tmp_path)
    universe = pd.DataFrame(
        [
            {
                "ticker": "FGP.L",
                "free_cashflow": 362_600_000.0,
                "free_cashflow_screen_ttm": 302_812_512.0,
                "market_cap": 973_000_000.0,
            }
        ]
    )
    enriched = enrich_universe_with_canonical_fcf(universe, tmp_path)
    row = enriched.iloc[0]
    assert row["free_cashflow_screen_ttm"] == 302_812_512.0
    assert row["free_cashflow"] == 362_600_000.0
    assert row["primary_fcf_basis"] == "filing_aligned"


def _fgp_fy2026_stale_bridge_sources(tmp_path: Path) -> None:
    sources = tmp_path / "research" / "FGP.L" / "sources"
    filings = sources / "filings" / "bodies"
    filings.mkdir(parents=True)
    (sources / "financials_annual.json").write_text(
        json.dumps(
            {
                "ticker": "FGP.L",
                "cash_flow": {
                    "2026": {
                        "Operating Cash Flow": 615_600_000.0,
                        "Capital Expenditure": -253_000_000.0,
                        "Free Cash Flow": 362_600_000.0,
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    (sources / "fcf_bridge.json").write_text(
        json.dumps(
            {
                "ticker": "FGP.L",
                "fiscal_year": "2026",
                "currency": "GBP",
                "resolved": True,
                "policy_basis": "company_adjusted",
                "policy_fcf": 113_500_000.0,
                "company_adjusted": 113_500_000.0,
            }
        ),
        encoding="utf-8",
    )
    rns_body = filings / "fy2026_results.txt"
    rns_body.write_text(
        "Free cash flow of £73.8m before acquisitions and returns",
        encoding="utf-8",
    )
    (sources / "filings" / "filings_index.json").write_text(
        json.dumps(
            {
                "filings": [
                    {
                        "period": "annual",
                        "published_at": "2026-06-18T08:00:00Z",
                        "has_body": True,
                        "body_path": str(rns_body),
                    }
                ]
            }
        ),
        encoding="utf-8",
    )


def test_suppress_fcf_yield_passes_fgp_style_73_8m_company_adj(tmp_path: Path):
    """Pipeline must flip FCF Yield when canonical is £73.8m and filing OCF−CapEx is ~5× larger."""
    _fgp_fy2026_stale_bridge_sources(tmp_path)
    universe = pd.DataFrame(
        [
            {
                "ticker": "FGP.L",
                "free_cashflow": 362_600_000.0,
                "market_cap": 973_000_000.0,
            }
        ]
    )
    universe = enrich_universe_with_canonical_fcf(universe, tmp_path)
    assert universe.iloc[0]["free_cashflow"] == pytest.approx(73_800_000.0)
    model_results = evaluate_universe(universe, models=[FCFYieldModel()])
    assert bool(model_results.loc[model_results["model_id"] == "fcf_yield", "passed"].iloc[0])
    model_results = pd.concat(
        [
            model_results,
            pd.DataFrame(
                [
                    {
                        "ticker": "FGP.L",
                        "model_id": "high_dividend",
                        "model_name": "High Dividend Yield",
                        "passed": True,
                        "score": 0.8,
                        "reasons": "[]",
                        "failed_criteria": "[]",
                    }
                ]
            ),
        ],
        ignore_index=True,
    )
    model_results = suppress_fcf_yield_passes(model_results, universe, output_dir=tmp_path)
    fcf_yield = model_results.loc[model_results["model_id"] == "fcf_yield"].iloc[0]
    assert bool(fcf_yield["passed"]) is False
    assert "FCF basis reconciliation" in str(fcf_yield["failed_criteria"])
    model_results = suppress_high_dividend_yield_passes(
        model_results,
        universe,
        output_dir=tmp_path,
    )
    high_div = model_results.loc[model_results["model_id"] == "high_dividend"].iloc[0]
    assert bool(high_div["passed"]) is False
    assert "Dividend yield suppressed" in str(high_div["failed_criteria"])


def test_enrich_universe_with_canonical_fcf_rebinds_stale_bridge_company_adjusted(
    tmp_path: Path,
):
    """Pipeline export must use filing-year £73.8m when fcf_bridge.json still holds £113.5m."""
    sources = tmp_path / "research" / "FGP.L" / "sources"
    filings = sources / "filings" / "bodies"
    filings.mkdir(parents=True)
    (sources / "financials_annual.json").write_text(
        json.dumps(
            {
                "ticker": "FGP.L",
                "cash_flow": {
                    "2026": {
                        "Operating Cash Flow": 615_600_000.0,
                        "Capital Expenditure": -253_000_000.0,
                        "Free Cash Flow": 362_600_000.0,
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    (sources / "fcf_bridge.json").write_text(
        json.dumps(
            {
                "ticker": "FGP.L",
                "fiscal_year": "2026",
                "currency": "GBP",
                "resolved": True,
                "policy_basis": "company_adjusted",
                "policy_fcf": 113_500_000.0,
                "company_adjusted": 113_500_000.0,
            }
        ),
        encoding="utf-8",
    )
    rns_body = filings / "fy2026_results.txt"
    rns_body.write_text(
        "Free cash flow of £73.8m before acquisitions and returns",
        encoding="utf-8",
    )
    (sources / "filings" / "filings_index.json").write_text(
        json.dumps(
            {
                "filings": [
                    {
                        "period": "annual",
                        "published_at": "2026-06-18T08:00:00Z",
                        "has_body": True,
                        "body_path": str(rns_body),
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    universe = pd.DataFrame([{"ticker": "FGP.L", "free_cashflow": 362_600_000.0}])
    enriched = enrich_universe_with_canonical_fcf(universe, tmp_path)
    assert enriched.iloc[0]["free_cashflow"] == pytest.approx(73_800_000.0)
    bundle = reconcile_fcf_for_ticker(
        "FGP.L",
        screen_ttm=362_600_000.0,
        output_dir=tmp_path,
    )
    assert bundle["company_adjusted_stale_year"] is True


def test_fcf_overlay_models_exclude_divergent_screen_ttm(tmp_path: Path):
    """FGP-style: canonical FCF must be filing-aligned, not Yahoo screen TTM or company-adj outlier."""
    _fgp_style_research_tree(tmp_path)
    universe = pd.DataFrame(
        [
            {
                "ticker": "FGP.L",
                "free_cashflow": 302_812_512.0,
                "free_cashflow_screen_ttm": 302_812_512.0,
                "market_cap": 973_000_000.0,
                "net_income": 116_200_000.0,
                "operating_cashflow": 615_600_000.0,
                "total_assets": 5_000_000_000.0,
            }
        ]
    )
    universe = enrich_universe_with_canonical_fcf(universe, tmp_path)
    universe = enrich_universe_with_filing_metrics(universe, tmp_path)
    assert universe.iloc[0]["free_cashflow"] == 362_600_000.0
    assert universe.iloc[0]["free_cashflow_screen_ttm"] == 302_812_512.0
    assert universe.iloc[0]["primary_fcf_basis"] == "filing_aligned"

    model_results = evaluate_universe(universe, models=[FCFYieldModel(), EarningsQualityModel()])
    fcf_yield = model_results.loc[model_results["model_id"] == "fcf_yield"].iloc[0]
    earnings_quality = model_results.loc[model_results["model_id"] == "earnings_quality"].iloc[0]

    assert "37.3" in str(fcf_yield["reasons"])
    assert bool(earnings_quality["passed"]) is True
    assert "FCF/NI=" in str(earnings_quality["reasons"])


@pytest.mark.committed_data
def test_suppress_fcf_yield_passes_skips_when_company_fcf_is_canonical(tmp_path: Path):
    _fgp_style_research_tree(tmp_path)
    universe = pd.DataFrame(
        [
            {
                "ticker": "FGP.L",
                "free_cashflow": 362_600_000.0,
                "market_cap": 973_000_000.0,
            }
        ]
    )
    universe = enrich_universe_with_canonical_fcf(universe, tmp_path)
    universe = enrich_universe_with_filing_metrics(universe, tmp_path)
    model_results = evaluate_universe(universe, models=[FCFYieldModel()])
    fcf_yield_before = model_results.loc[model_results["model_id"] == "fcf_yield", "passed"].iloc[0]
    assert bool(fcf_yield_before) is True

    model_results = suppress_fcf_yield_passes(model_results, universe, output_dir=tmp_path)
    fcf_yield = model_results.loc[model_results["model_id"] == "fcf_yield"].iloc[0]
    assert bool(fcf_yield["passed"]) is True
    assert "FCF basis reconciliation" not in str(fcf_yield["failed_criteria"])


def test_enrich_universe_with_filing_metrics_canonicalizes_earnings_growth(tmp_path: Path):
    _fgp_style_research_tree(tmp_path)
    universe = pd.DataFrame(
        [
            {
                "ticker": "FGP.L",
                "earnings_growth": -0.059,
            }
        ]
    )
    enriched = enrich_universe_with_filing_metrics(universe, tmp_path)
    row = enriched.iloc[0]
    assert row["earnings_growth_screen_ttm"] == pytest.approx(-0.059)
    assert row["earnings_growth"] == pytest.approx(row["basic_eps_growth_pct"])


def test_enrich_universe_with_filing_metrics_computes_dual_dividend_coverage(tmp_path: Path):
    sources = tmp_path / "research" / "MEGP.L" / "sources"
    filings_dir = sources / "filings" / "bodies"
    filings_dir.mkdir(parents=True)
    body_path = filings_dir / "annual.txt"
    body_path.write_text(
        "Cash generated from operations £115.5m while net cash generated from operating "
        "activities was £90.8m.",
        encoding="utf-8",
    )
    (sources / "filings" / "filings_index.json").write_text(
        json.dumps(
            {
                "filings": [
                    {
                        "id": "annual",
                        "period": "annual",
                        "has_body": True,
                        "body_path": str(body_path),
                        "published_at": "2026-03-23",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    financials = {
        "cash_flow": {
            "2025": {
                "Operating Cash Flow": 90_762_000.0,
                "Capital Expenditure": -65_609_000.0,
                "Free Cash Flow": 25_153_000.0,
                "Cash Dividends Paid": -29_769_000.0,
            }
        }
    }
    (sources / "financials_annual.json").write_text(json.dumps(financials), encoding="utf-8")

    enriched = enrich_universe_with_filing_metrics(
        pd.DataFrame([{"ticker": "MEGP.L", "name": "ME Group International plc"}]),
        tmp_path,
    )
    row = enriched.iloc[0]

    assert row["operating_cashflow"] == pytest.approx(90_762_000.0)
    assert row["operating_cashflow_gross"] == pytest.approx(115_500_000.0)
    assert row["fcf_dividend_coverage_net"] == pytest.approx(25_153_000.0 / 29_769_000.0)
    assert row["fcf_dividend_coverage_gross"] == pytest.approx(49_891_000.0 / 29_769_000.0)


def test_enrich_universe_dual_coverage_ignores_interim_gross_ocf(tmp_path: Path):
    """Annual gross OCF must not be replaced by a newer interim filing body (MEGP −0.90× artefact)."""
    sources = tmp_path / "research" / "MEGP.L" / "sources"
    filings_dir = sources / "filings" / "bodies"
    filings_dir.mkdir(parents=True)
    annual_body = filings_dir / "annual.txt"
    annual_body.write_text(
        "Cash generated from operations £115.5m while net cash generated from operating "
        "activities was £90.8m.",
        encoding="utf-8",
    )
    interim_body = filings_dir / "interim.txt"
    interim_body.write_text(
        "Cash generated from operations £38.7m while net cash generated from operating "
        "activities was £38.7m.",
        encoding="utf-8",
    )
    (sources / "filings" / "filings_index.json").write_text(
        json.dumps(
            {
                "filings": [
                    {
                        "id": "interim",
                        "period": "interim",
                        "has_body": True,
                        "body_path": str(interim_body),
                        "published_at": "2026-07-13",
                    },
                    {
                        "id": "annual",
                        "period": "annual",
                        "has_body": True,
                        "body_path": str(annual_body),
                        "published_at": "2026-03-23",
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    financials = {
        "cash_flow": {
            "2025": {
                "Operating Cash Flow": 90_762_000.0,
                "Capital Expenditure": -65_609_000.0,
                "Free Cash Flow": 25_153_000.0,
                "Cash Dividends Paid": -29_769_000.0,
            }
        }
    }
    (sources / "financials_annual.json").write_text(json.dumps(financials), encoding="utf-8")

    enriched = enrich_universe_with_filing_metrics(
        pd.DataFrame([{"ticker": "MEGP.L", "name": "ME Group International plc"}]),
        tmp_path,
    )
    row = enriched.iloc[0]

    assert row["operating_cashflow_gross"] == pytest.approx(115_500_000.0)
    assert row["fcf_dividend_coverage_gross"] == pytest.approx(49_891_000.0 / 29_769_000.0)
    assert row["fcf_dividend_coverage_gross"] > 1.0
    assert row["fcf_dividend_coverage_net"] == pytest.approx(25_153_000.0 / 29_769_000.0)


def test_enrich_signals_with_interim_quality_overlay_uses_annual_gross_coverage(tmp_path: Path):
    sources = tmp_path / "research" / "MEGP.L" / "sources"
    filings_dir = sources / "filings" / "bodies"
    filings_dir.mkdir(parents=True)
    annual_body = filings_dir / "annual.txt"
    annual_body.write_text(
        "Cash generated from operations £115.5m while net cash generated from operating "
        "activities was £90.8m.",
        encoding="utf-8",
    )
    interim_body = filings_dir / "interim.txt"
    interim_body.write_text(
        "Cash generated from operations £38.7m. "
        "Diluted earnings per share of 6.48 pence, a decline of 3.9%.",
        encoding="utf-8",
    )
    (sources / "filings" / "filings_index.json").write_text(
        json.dumps(
            {
                "filings": [
                    {
                        "id": "interim",
                        "period": "interim",
                        "has_body": True,
                        "body_path": str(interim_body),
                        "published_at": "2026-07-13",
                    },
                    {
                        "id": "annual",
                        "period": "annual",
                        "has_body": True,
                        "body_path": str(annual_body),
                        "published_at": "2026-03-23",
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    financials = {
        "cash_flow": {
            "2025": {
                "Operating Cash Flow": 90_762_000.0,
                "Capital Expenditure": -65_609_000.0,
                "Free Cash Flow": 25_153_000.0,
                "Cash Dividends Paid": -29_769_000.0,
            }
        }
    }
    (sources / "financials_annual.json").write_text(json.dumps(financials), encoding="utf-8")

    universe = pd.DataFrame(
        [{"ticker": "MEGP.L", "name": "ME Group International plc", "signal": "strong_buy"}]
    )
    enriched = enrich_universe_with_filing_metrics(universe, tmp_path)
    enriched["passed_families"] = "cheapness,quality,dividend,garp,risk"

    overlayed = enrich_signals_with_interim_quality_overlay(enriched, pd.DataFrame())
    row = overlayed.iloc[0]

    assert row["fcf_dividend_coverage_gross"] == pytest.approx(49_891_000.0 / 29_769_000.0)
    assert bool(row["interim_quality_overlay"]) is True
    assert row["adjusted_signal"] == "buy"


def test_enrich_signals_with_interim_quality_overlay_not_triggered_on_annual_gross_cover():
    signals = pd.DataFrame(
        [
            {
                "ticker": "TEST.L",
                "signal": "strong_buy",
                "passed_families": "cheapness,quality,dividend,garp,risk",
                "interim_eps_decline_pct": 0.039,
                "fcf_dividend_coverage_gross": 1.68,
            }
        ]
    )

    enriched = enrich_signals_with_interim_quality_overlay(signals, pd.DataFrame())

    assert bool(enriched.iloc[0]["interim_quality_overlay"]) is False
    assert enriched.iloc[0]["adjusted_signal"] == "strong_buy"


def test_parse_advertising_revenue_share_from_itv_style_tables():
    from value_investor.scoring.fcf import parse_advertising_revenue_share

    body = "Total advertising revenue 1,723 1,820 (5)\nTotal external revenue 3,511 3,488 1\n"
    share = parse_advertising_revenue_share(body)
    assert share is not None
    assert share == pytest.approx(1_723 / 3_511, rel=1e-4)


def test_enrich_signals_with_media_cyclical_thin_fcf_overlay_caps_itv_like_profile():
    from value_investor.scoring.fcf_basis_overlay import (
        enrich_signals_with_media_cyclical_thin_fcf_overlay,
    )

    signals = pd.DataFrame(
        [
            {
                "ticker": "ITV.L",
                "signal": "strong_buy",
                "conviction_score": 0.53,
                "fcf_dividend_coverage_net": 1.0,
                "advertising_revenue_share": 0.49,
            }
        ]
    )
    model_results = pd.DataFrame(
        [
            {
                "ticker": "ITV.L",
                "model_id": "piotroski_f",
                "model_name": "Piotroski F-Score",
                "passed": False,
                "score": 3 / 9,
                "reasons": "['F-Score=3/9']",
                "failed_criteria": "[]",
            },
        ]
    )

    enriched = enrich_signals_with_media_cyclical_thin_fcf_overlay(
        signals,
        model_results,
    )
    row = enriched.iloc[0]

    assert bool(row["media_cyclical_thin_fcf_overlay"]) is True
    assert row["adjusted_signal"] == "buy"
    assert row["conviction_score"] == pytest.approx(0.53 * 0.85)
    assert bool(row["cyclical_exposure_detected"]) is True


def test_enrich_signals_with_dividend_sustainability_overlay_caps_itv_like_profile():
    from value_investor.scoring.fcf_basis_overlay import (
        enrich_signals_with_dividend_sustainability_overlay,
    )

    signals = pd.DataFrame(
        [
            {
                "ticker": "ITV.L",
                "signal": "strong_buy",
                "conviction_score": 0.53,
                "fcf_dividend_coverage_net": 1.0,
            }
        ]
    )
    model_results = pd.DataFrame(
        [
            {
                "ticker": "ITV.L",
                "model_id": "high_dividend",
                "model_name": "High Dividend Yield",
                "passed": True,
                "score": 0.9,
                "reasons": "[]",
                "failed_criteria": "[]",
            },
            {
                "ticker": "ITV.L",
                "model_id": "piotroski_f",
                "model_name": "Piotroski F-Score",
                "passed": False,
                "score": 3 / 9,
                "reasons": "['F-Score=3/9']",
                "failed_criteria": "[]",
            },
        ]
    )

    enriched = enrich_signals_with_dividend_sustainability_overlay(signals, model_results)
    row = enriched.iloc[0]

    assert bool(row["dividend_sustainability_overlay"]) is True
    assert row["adjusted_signal"] == "buy"
    assert row["conviction_score"] == pytest.approx(0.53 * 0.85)


def test_resolve_statutory_dividend_coverage_prefers_ocf_minus_capex_over_stored_net():
    from value_investor.scoring.dividend_sustainability_overlay import (
        resolve_statutory_dividend_coverage_for_overlay,
    )

    cover = resolve_statutory_dividend_coverage_for_overlay(
        fcf_dividend_coverage_net=1.2,
        operating_cashflow=202_000_000.0,
        capital_expenditure=-54_000_000.0,
        dividends_paid=200_000_000.0,
    )
    assert cover == pytest.approx(148_000_000.0 / 200_000_000.0)


def test_resolve_statutory_dividend_coverage_uses_filing_fcf_when_screen_ttm_diverges():
    from value_investor.scoring.dividend_sustainability_overlay import (
        resolve_statutory_dividend_coverage_for_overlay,
    )

    cover = resolve_statutory_dividend_coverage_for_overlay(
        fcf_dividend_coverage_net=1.68,
        dividends_paid=29_769_000.0,
        free_cashflow=25_153_000.0,
        filing_aligned=25_153_000.0,
        screen_ttm=15_565_750.0,
        fcf_definition_divergence=True,
    )
    assert cover == pytest.approx(25_153_000.0 / 29_769_000.0)


def test_resolve_dividend_overlay_free_cashflow_prefers_filing_when_screen_column_stale():
    from value_investor.scoring.dividend_yield_overlay import resolve_dividend_overlay_free_cashflow

    row = {
        "ticker": "MEGP.L",
        "free_cashflow": 15_565_750.0,
        "free_cashflow_screen_ttm": 15_565_750.0,
        "fcf_definition_divergence": True,
        "fcf": {
            "filing_aligned": 25_153_000.0,
            "screen_ttm": 15_565_750.0,
            "currency": "GBP",
        },
    }
    assert resolve_dividend_overlay_free_cashflow(row) == pytest.approx(25_153_000.0)


def test_enforce_filing_aligned_dividend_coverage_in_snapshot_megp_style():
    from value_investor.scoring.dividend_sustainability_overlay import (
        enforce_filing_aligned_dividend_coverage_in_snapshot,
    )

    snapshot = {
        "ticker": "MEGP.L",
        "fcf_definition_divergence": True,
        "fcf_dividend_coverage_net": 1.68,
        "dividends_paid": 29_769_000.0,
        "free_cashflow": 15_565_750.0,
        "free_cashflow_screen_ttm": 15_565_750.0,
        "fcf": {
            "filing_aligned": 25_153_000.0,
            "screen_ttm": 15_565_750.0,
            "currency": "GBP",
        },
    }
    enforced = enforce_filing_aligned_dividend_coverage_in_snapshot(snapshot)
    assert enforced["fcf_dividend_coverage_net"] == pytest.approx(25_153_000.0 / 29_769_000.0)


def test_enrich_universe_canonical_fcf_megp_style_company_kpi_matches_screen():
    """MEGP-style: company KPI tracks Yahoo TTM while statutory filing FCF is higher."""
    universe = pd.DataFrame(
        [
            {
                "ticker": "MEGP.L",
                "free_cashflow": 15_565_750.0,
                "free_cashflow_screen_ttm": 15_565_750.0,
                "market_cap": 800_000_000.0,
            }
        ]
    )
    bundle = reconcile_fcf(
        screen_ttm=15_565_750.0,
        company_adjusted=15_565_750.0,
        company_adjusted_currency="GBP",
        filing_currency="GBP",
        filing_aligned_override=25_153_000.0,
        filing_aligned_source="test",
    )
    from unittest.mock import patch

    with patch(
        "value_investor.scoring.fcf.reconcile_fcf_for_ticker",
        return_value=bundle,
    ):
        enriched = enrich_universe_with_canonical_fcf(universe, None)
    row = enriched.iloc[0]
    assert row["primary_fcf"] == pytest.approx(25_153_000.0)
    assert row["primary_fcf_basis"] == "filing_aligned"
    assert row["free_cashflow"] == pytest.approx(25_153_000.0)


def test_enforce_fcf_basis_in_snapshot_recomputes_dividend_cover_on_filing_screen_gap():
    from value_investor.scoring.snapshot import enforce_fcf_basis_in_snapshot

    snapshot = {
        "ticker": "AEP.L",
        "signal": "strong_buy",
        "adjusted_signal": "strong_buy",
        "conviction_score": 0.45,
        "research_verdict": "watchlist",
        "fcf_definition_divergence": True,
        "fcf_dividend_coverage_net": 2.1,
        "dividends_paid": 40_000_000.0,
        "free_cashflow": 45_442_000.0,
        "free_cashflow_screen_ttm": 45_442_000.0,
        "fcf": {
            "filing_aligned": 83_641_000.0,
            "screen_ttm": 45_442_000.0,
            "currency": "GBP",
        },
    }
    enforced = enforce_fcf_basis_in_snapshot(snapshot, model_results=pd.DataFrame())
    assert enforced["fcf_dividend_coverage_net"] == pytest.approx(83_641_000.0 / 40_000_000.0)


def test_dividend_sustainability_overlay_triggers_on_statutory_ocf_when_stored_net_high():
    from value_investor.scoring.dividend_sustainability_overlay import (
        dividend_sustainability_overlay_triggered,
    )

    model_results = pd.DataFrame(
        [
            {
                "ticker": "ITV.L",
                "model_id": "high_dividend",
                "passed": True,
            },
            {
                "ticker": "ITV.L",
                "model_id": "piotroski_f",
                "passed": False,
                "score": 3 / 9,
            },
        ]
    )
    assert dividend_sustainability_overlay_triggered(
        ticker_models=model_results,
        fcf_dividend_coverage_net=1.2,
        operating_cashflow=202_000_000.0,
        capital_expenditure=-54_000_000.0,
        dividends_paid=200_000_000.0,
    )


def test_apply_dividend_sustainability_export_enforcement_caps_conviction_when_signal_precapped():
    from value_investor.scoring.fcf_basis_overlay import (
        apply_dividend_sustainability_export_enforcement,
    )

    model_results = pd.DataFrame(
        [
            {
                "ticker": "ITV.L",
                "model_id": "high_dividend",
                "model_name": "High Dividend Yield",
                "passed": True,
                "score": 0.9,
                "reasons": "[]",
                "failed_criteria": "[]",
            },
            {
                "ticker": "ITV.L",
                "model_id": "piotroski_f",
                "model_name": "Piotroski F-Score",
                "passed": False,
                "score": 3 / 9,
                "reasons": "['F-Score=3/9']",
                "failed_criteria": "[]",
            },
        ]
    )
    triggered, _, adjusted, conviction = apply_dividend_sustainability_export_enforcement(
        signal="strong_buy",
        adjusted_signal="buy",
        conviction_score=0.53,
        ticker_models=model_results,
        dividend_sustainability_overlay=True,
        fcf_dividend_coverage_net=1.0,
    )
    assert triggered is True
    assert adjusted == "buy"
    assert conviction == pytest.approx(0.53 * 0.85)


def test_apply_dividend_sustainability_export_enforcement_maps_watchlist_to_caution():
    from value_investor.scoring.fcf_basis_overlay import (
        apply_dividend_sustainability_export_enforcement,
    )

    triggered, cut_flagged, adjusted, conviction = apply_dividend_sustainability_export_enforcement(
        signal="strong_buy",
        adjusted_signal="strong_buy",
        conviction_score=0.45,
        ticker_models=_megp_dividend_overlay_model_results(),
        fcf_dividend_coverage_net=0.84,
        interim_dividend_cut_pct=0.065,
        research_verdict="watchlist",
    )
    assert triggered is False
    assert cut_flagged is True
    assert adjusted == "buy"
    assert conviction == pytest.approx(0.45 * 0.85)


def _megp_dividend_overlay_model_results() -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "ticker": "MEGP.L",
                "model_id": "high_dividend",
                "model_name": "High Dividend Yield",
                "passed": True,
                "score": 0.9,
                "reasons": "['yield=7.6%']",
                "failed_criteria": "[]",
            },
            {
                "ticker": "MEGP.L",
                "model_id": "fcf_yield",
                "model_name": "FCF Yield",
                "passed": False,
                "score": 0.3,
                "reasons": "[]",
                "failed_criteria": "['FCF yield 3.7% below 5%']",
            },
            {
                "ticker": "MEGP.L",
                "model_id": "earnings_quality",
                "model_name": "Earnings Quality",
                "passed": False,
                "score": 0.5,
                "reasons": "[]",
                "failed_criteria": "['weak free-cash conversion']",
            },
        ]
    )


def test_enforce_fcf_basis_maps_watchlist_research_to_caution_when_interim_cut_and_thin_cover():
    """MEGP-style neutral/watchlist research must caution-cap when interim cut meets thin cover."""
    from value_investor.scoring.snapshot import enforce_fcf_basis_in_snapshot

    snapshot = {
        "ticker": "MEGP.L",
        "signal": "strong_buy",
        "adjusted_signal": "strong_buy",
        "research_verdict": "watchlist",
        "conviction_score": 0.45,
        "interim_dividend_cut_pct": 0.065,
        "fcf_dividend_coverage_net": 0.84,
    }
    enforced = enforce_fcf_basis_in_snapshot(
        snapshot,
        model_results=_megp_dividend_overlay_model_results(),
    )
    assert enforced["interim_dividend_cut_flagged"] is True
    assert enforced["signal"] == "strong_buy"
    assert enforced["research_verdict"] == "caution"
    assert enforced["adjusted_signal"] == "buy"
    assert enforced["conviction_score"] == pytest.approx(0.45 * 0.85)


def test_enforce_fcf_basis_skips_watchlist_caution_when_research_accumulate():
    from value_investor.scoring.snapshot import enforce_fcf_basis_in_snapshot

    snapshot = {
        "ticker": "MEGP.L",
        "signal": "strong_buy",
        "adjusted_signal": "strong_buy",
        "research_verdict": "accumulate",
        "conviction_score": 0.45,
        "interim_dividend_cut_pct": 0.065,
        "fcf_dividend_coverage_net": 0.84,
    }
    enforced = enforce_fcf_basis_in_snapshot(
        snapshot,
        model_results=_megp_dividend_overlay_model_results(),
    )
    assert enforced["interim_dividend_cut_flagged"] is True
    assert enforced["research_verdict"] == "accumulate"
    assert enforced["adjusted_signal"] == "strong_buy"


def test_enforce_fcf_basis_in_snapshot_applies_dividend_sustainability_overlay_itv_style():
    model_results = pd.DataFrame(
        [
            {
                "ticker": "ITV.L",
                "model_id": "high_dividend",
                "model_name": "High Dividend Yield",
                "passed": True,
                "score": 0.9,
                "reasons": "[]",
                "failed_criteria": "[]",
            },
            {
                "ticker": "ITV.L",
                "model_id": "piotroski_f",
                "model_name": "Piotroski F-Score",
                "passed": False,
                "score": 3 / 9,
                "reasons": "['F-Score=3/9']",
                "failed_criteria": "[]",
            },
        ]
    )
    snapshot = {
        "ticker": "ITV.L",
        "signal": "strong_buy",
        "adjusted_signal": "buy",
        "conviction_score": 0.53,
        "fcf_dividend_coverage_net": 1.0,
        "fcf_basis_overlay": True,
        "dividend_sustainability_overlay": False,
        "advertising_revenue_share": 0.2,
    }
    enforced = enforce_fcf_basis_in_snapshot(snapshot, model_results=model_results)
    assert enforced["dividend_sustainability_overlay"] is True
    assert enforced["adjusted_signal"] == "buy"
    assert enforced["conviction_score"] == pytest.approx(0.53 * 0.85)


def test_enrich_signals_with_cyclical_exposure_overlay_flags_megp_like_profile():
    from value_investor.scoring.cyclical_exposure_overlay import (
        enrich_signals_with_cyclical_exposure_overlay,
    )

    signals = pd.DataFrame(
        [
            {
                "ticker": "MEGP.L",
                "signal": "strong_buy",
                "passed_families": "cheapness,quality,dividend,garp,risk",
                "interim_eps_decline_pct": 0.039,
                "dividends_paid": 29_769_000.0,
                "fcf_dividend_coverage_net": 0.85,
                "cyclical_exposure_detected": True,
            }
        ]
    )

    enriched = enrich_signals_with_cyclical_exposure_overlay(signals, pd.DataFrame())

    assert bool(enriched.iloc[0]["cyclical_exposure_overlay"]) is True
    assert enriched.iloc[0]["adjusted_signal"] == "buy"


def test_photobooth_cyclical_parsing_and_profile_fixture():
    from value_investor.scoring.photobooth_cyclical_overlay import (
        max_photobooth_interim_month_revenue_decline_pct,
        photobooth_cyclical_profile_detected,
        principal_risk_cyclical_language_detected,
    )

    principal_risk_body = (
        "Principal risks and uncertainties\n"
        "A recession or reduction in discretionary spending could reduce photobooth demand.\n"
        "Sustainability at ME Group\n"
    )
    trading_update = (
        "Trading Update\n"
        "Photo.ME revenue down 17% in April compared with a decline of 6% in H1 2026.\n"
    )

    assert principal_risk_cyclical_language_detected(principal_risk_body) is True
    assert (
        principal_risk_cyclical_language_detected("Principal risks\nAudit timetable only.\n")
        is False
    )
    assert max_photobooth_interim_month_revenue_decline_pct(trading_update) == pytest.approx(0.17)
    assert photobooth_cyclical_profile_detected(
        principal_risk_cyclical=True,
        photobooth_interim_revenue_decline_pct=0.17,
    )
    assert not photobooth_cyclical_profile_detected(
        principal_risk_cyclical=True,
        photobooth_interim_revenue_decline_pct=0.08,
    )


def test_enrich_signals_with_photobooth_cyclical_detection_from_indexed_filings(tmp_path: Path):
    from value_investor.scoring.cyclical_exposure_overlay import (
        enrich_signals_with_cyclical_exposure_overlay,
    )
    from value_investor.scoring.photobooth_cyclical_overlay import (
        enrich_signals_with_photobooth_cyclical_detection,
    )

    ticker = "MEGP.L"
    filings_dir = tmp_path / "research" / ticker / "sources" / "filings"
    bodies_dir = filings_dir / "bodies"
    bodies_dir.mkdir(parents=True)
    annual_body = bodies_dir / "annual_pr.txt"
    annual_body.write_text(
        "Principal risks and uncertainties\n"
        "Consumer spending and recession risk may reduce vending revenue.\n"
        "Sustainability\n",
        encoding="utf-8",
    )
    trading_body = bodies_dir / "trading.txt"
    trading_body.write_text(
        "Photo.ME revenue down 17% in April compared with prior year trends.\n",
        encoding="utf-8",
    )
    write_json(
        filings_dir / "filings_index.json",
        {
            "filings": [
                {
                    "id": "annual_pr",
                    "period": "annual",
                    "published_at": "2026-03-23T00:00:00+00:00",
                    "has_body": True,
                    "body_path": str(annual_body),
                },
                {
                    "id": "trading",
                    "period": "interim",
                    "published_at": "2026-06-01T00:00:00+00:00",
                    "has_body": True,
                    "body_path": str(trading_body),
                },
            ]
        },
    )

    signals = pd.DataFrame(
        [
            {
                "ticker": ticker,
                "signal": "strong_buy",
                "passed_families": "cheapness,quality,dividend,garp,risk",
                "dividends_paid": 29_769_000.0,
                "fcf_dividend_coverage_net": 0.85,
            }
        ]
    )
    detected = enrich_signals_with_photobooth_cyclical_detection(signals, output_dir=tmp_path)
    row = detected.iloc[0]
    assert bool(row["principal_risk_cyclical_detected"]) is True
    assert row["photobooth_interim_revenue_decline_pct"] == pytest.approx(0.17)
    assert bool(row["photobooth_cyclical_detected"]) is True
    assert bool(row["cyclical_exposure_detected"]) is True

    enriched = enrich_signals_with_cyclical_exposure_overlay(
        detected, pd.DataFrame(), output_dir=tmp_path
    )
    assert bool(enriched.iloc[0]["cyclical_exposure_overlay"]) is True
    assert enriched.iloc[0]["adjusted_signal"] == "buy"


def test_enrich_signals_with_healthcare_price_erosion_overlay_caps_hik_like_profile():
    from value_investor.scoring.healthcare_price_erosion_overlay import (
        enrich_signals_with_healthcare_price_erosion_overlay,
    )

    signals = pd.DataFrame(
        [
            {
                "ticker": "HIK.L",
                "sector": "Health Care",
                "signal": "strong_buy",
                "passed_families": "quality,dividend,garp,risk",
                "healthcare_price_erosion_detected": True,
            }
        ]
    )
    model_results = pd.DataFrame(
        [
            {
                "ticker": "HIK.L",
                "model_id": model_id,
                "passed": False,
                "score": 0.2,
            }
            for model_id in ("high_dividend", "fcf_yield", "earnings_yield", "low_pe_high_yield")
        ]
        + [
            {
                "ticker": "HIK.L",
                "model_id": "buffett_quality",
                "passed": True,
                "score": 0.8,
            }
        ]
    )

    enriched = enrich_signals_with_healthcare_price_erosion_overlay(signals, model_results)

    assert bool(enriched.iloc[0]["healthcare_price_erosion_overlay"]) is True
    assert enriched.iloc[0]["adjusted_signal"] == "buy"


def test_parse_adjusted_net_debt_gbp_from_filing_prose_and_ocr_table():
    assert parse_adjusted_net_debt_gbp("Adjusted net debt of £137.7m at year-end") == pytest.approx(
        137_700_000.0
    )
    assert parse_adjusted_net_debt_gbp("Adjusted net debt? 1377 869") == pytest.approx(
        137_700_000.0
    )
    assert parse_adjusted_net_debt_gbp("Adjusted net cash of £109.9m at year-end") == pytest.approx(
        -109_900_000.0
    )


def test_leverage_override_triggered_when_yahoo_de_high_and_filing_net_debt_modest():
    assert leverage_override_triggered(yahoo_de=161.0, filing_adjusted_net_debt_gbp=137_700_000.0)
    assert not leverage_override_triggered(
        yahoo_de=161.0, filing_adjusted_net_debt_gbp=250_000_000.0
    )
    assert not leverage_override_triggered(yahoo_de=80.0, filing_adjusted_net_debt_gbp=50_000_000.0)


@pytest.mark.committed_data
def test_enrich_universe_with_leverage_override_replaces_high_yahoo_de(tmp_path: Path):
    ticker = "FGP.L"
    sources = tmp_path / "research" / ticker / "sources"
    filings_dir = sources / "filings"
    bodies_dir = filings_dir / "bodies"
    bodies_dir.mkdir(parents=True)
    body_path = bodies_dir / "annual.txt"
    body_path.write_text(
        "FY results: Adjusted net debt of £137.7m; leverage policy below 2.0x.\n",
        encoding="utf-8",
    )
    write_json(
        filings_dir / "filings_index.json",
        {
            "filings": [
                {
                    "period": "annual",
                    "published_at": "2026-06-20T00:00:00+00:00",
                    "has_body": True,
                    "body_path": str(body_path),
                }
            ]
        },
    )
    write_json(
        sources / "financials_annual.json",
        {
            "balance_sheet": {
                "2026": {"Stockholders Equity": 710_000_000.0},
            }
        },
    )

    universe = pd.DataFrame([{"ticker": ticker, "debt_to_equity": 161.0}])
    enriched = enrich_universe_with_leverage_override(universe, tmp_path)
    row = enriched.iloc[0]

    assert row["leverage_override"] is True
    assert row["dual_leverage_display"] is True
    assert row["debt_to_equity_yahoo"] == pytest.approx(161.0)
    assert row["filing_adjusted_net_debt_gbp"] == pytest.approx(137_700_000.0)
    assert row["debt_to_equity"] == pytest.approx(137_700_000.0 / 710_000_000.0 * 100.0)

    graham = GrahamEnterprisingModel().evaluate(row.to_dict())
    assert "excessive leverage" not in graham.failed_criteria
    assert any("Debt/equity" in reason and "100%" in reason for reason in graham.reasons)


def _mgns_style_ch_annual_payload() -> dict:
    return {
        "ticker": "MGNS.L",
        "year_count": 2,
        "years": [
            {
                "year": 2024,
                "adjusted_operating_margin_pct": 3.58,
                "secured_workload_to_revenue_ratio": 2.51,
            },
            {
                "year": 2025,
                "adjusted_operating_margin_pct": 4.5,
                "secured_workload_to_revenue_ratio": 2.386,
            },
        ],
        "latest_secured_workload_to_revenue_ratio": 2.386,
    }


def test_eng_20260919_13_ch_backlog_margin_cyclical_overlay_despite_passing_piotroski(
    tmp_path: Path,
):
    from value_investor.scoring.cyclical_exposure_overlay import (
        enrich_signals_with_cyclical_exposure_overlay,
    )
    from value_investor.scoring.uk_contractor_overlay import (
        adjusted_margin_at_multi_year_high,
        ch_backlog_margin_cyclical_detected,
        enrich_signals_with_uk_contractor_detection,
        secured_workload_to_revenue_exceeds_threshold,
    )

    payload = _mgns_style_ch_annual_payload()
    assert secured_workload_to_revenue_exceeds_threshold(payload)
    assert adjusted_margin_at_multi_year_high(payload)
    assert ch_backlog_margin_cyclical_detected(payload)

    ticker = "MGNS.L"
    sources = tmp_path / "research" / ticker / "sources"
    sources.mkdir(parents=True)
    (sources / "financials_annual.json").write_text(
        json.dumps(
            {
                "cash_flow": {"2025": {"Free Cash Flow": 363_000_000.0}},
                "ch_annual_year_in_numbers": payload,
            }
        ),
        encoding="utf-8",
    )

    signals = pd.DataFrame(
        [
            {
                "ticker": ticker,
                "name": "Morgan Sindall Group PLC",
                "sector": "Industrials",
                "signal": "strong_buy",
                "passed_families": "cheapness,quality,dividend,garp,risk",
                "uk_contractor": True,
                "free_cashflow": 363_000_000.0,
            }
        ]
    )
    model_results = pd.DataFrame(
        [
            {
                "ticker": ticker,
                "model_id": "piotroski_f",
                "model_name": "Piotroski F-Score",
                "passed": True,
                "score": 0.85,
                "reasons": "[]",
                "failed_criteria": "[]",
            }
        ]
    )

    detected = enrich_signals_with_uk_contractor_detection(signals, output_dir=tmp_path)
    row = detected.iloc[0]
    assert bool(row["uk_contractor_ch_backlog_margin_cyclical_detected"]) is True
    assert bool(row["cyclical_exposure_detected"]) is True
    assert bool(row.get("uk_contractor_revenue_fcf_warning") or False) is False

    enriched = enrich_signals_with_cyclical_exposure_overlay(
        detected,
        model_results,
        output_dir=tmp_path,
    )
    assert bool(enriched.iloc[0]["cyclical_exposure_overlay"]) is True
    assert enriched.iloc[0]["adjusted_signal"] == "buy"


def test_uk_contractor_revenue_fcf_warning_triggers_overlays():
    from value_investor.scoring.cash_conversion_overlay import (
        enrich_signals_with_cash_conversion_overlay,
    )
    from value_investor.scoring.cyclical_exposure_overlay import (
        enrich_signals_with_cyclical_exposure_overlay,
    )
    from value_investor.scoring.uk_contractor_overlay import (
        enrich_signals_with_uk_contractor_detection,
        revenue_fcf_divergence_warning,
    )

    assert revenue_fcf_divergence_warning(
        revenue_growth_pct=-0.16,
        free_cashflow=63.1e6,
        free_cashflow_prev=40.0e6,
        mix_notes_confirmed=False,
    )
    assert not revenue_fcf_divergence_warning(
        revenue_growth_pct=-0.16,
        free_cashflow=63.1e6,
        free_cashflow_prev=40.0e6,
        mix_notes_confirmed=True,
    )

    signals = pd.DataFrame(
        [
            {
                "ticker": "COST.L",
                "name": "Costain Group PLC",
                "sector": "Industrials",
                "signal": "strong_buy",
                "passed_families": "cheapness,quality,dividend,garp,risk",
                "uk_contractor": True,
                "public_capex_exposure_detected": True,
                "filing_mix_notes_confirmed": False,
                "revenue_growth_filing_pct": -0.16,
                "free_cashflow": 63.1e6,
                "free_cashflow_prev": 40.0e6,
            }
        ]
    )
    detected = enrich_signals_with_uk_contractor_detection(signals)
    assert bool(detected.iloc[0]["cyclical_exposure_detected"]) is True
    assert bool(detected.iloc[0]["uk_contractor_revenue_fcf_warning"]) is True

    model_results = pd.DataFrame(columns=["ticker", "model_id", "passed", "score", "reasons"])
    enriched = enrich_signals_with_cash_conversion_overlay(detected, model_results)
    assert bool(enriched.iloc[0]["cash_conversion_overlay"]) is True
    assert enriched.iloc[0]["adjusted_signal"] == "buy"

    enriched = enrich_signals_with_cyclical_exposure_overlay(enriched, model_results)
    assert bool(enriched.iloc[0]["cyclical_exposure_overlay"]) is True
    assert enriched.iloc[0]["adjusted_signal"] == "buy"


def _jsg_style_research_sources(tmp_path: Path) -> None:
    sources = tmp_path / "research" / "JSG.L" / "sources"
    sources.mkdir(parents=True)
    (sources / "financials_annual.json").write_text(
        json.dumps(
            {
                "ticker": "JSG.L",
                "quarterly_cashflow": {},
                "cash_flow": {
                    "2025": {
                        "Operating Cash Flow": 139_900_000.0,
                        "Capital Expenditure": -39_300_000.0,
                        "Free Cash Flow": 100_600_000.0,
                    }
                },
            }
        ),
        encoding="utf-8",
    )


def test_enrich_universe_preserves_jsg_style_divergent_screen_ttm(tmp_path: Path):
    """Yahoo annual FCF must not overwrite a divergent trailing screen TTM when TTM is suppressed."""
    _jsg_style_research_sources(tmp_path)
    universe = pd.DataFrame(
        [
            {
                "ticker": "JSG.L",
                "free_cashflow": 100_600_000.0,
                "free_cashflow_screen_ttm": 27_400_000.0,
                "market_cap": 2_000_000_000.0,
                "dividend_yield": 0.032,
            }
        ]
    )
    enriched = enrich_universe_with_canonical_fcf(universe, tmp_path)
    enriched = enrich_universe_with_filing_metrics(enriched, tmp_path)
    row = enriched.iloc[0]
    assert row["free_cashflow_screen_ttm"] == pytest.approx(27_400_000.0)
    assert row["fcf_definition_divergence"] is True
    assert row["fcf_divergence_flagged"] is True


def test_dividend_yield_family_suppressed_from_fcf_basis_registry_only():
    """Registry-only export rows must fail-closed without top-level filing_aligned on ``fcf``."""
    from value_investor.scoring.dividend_yield_overlay import (
        dividend_yield_family_fcf_basis_suppressed,
        enforce_dividend_yield_family_in_snapshot,
    )

    snapshot = {
        "ticker": "JSG.L",
        "passed_families": "cheapness,quality,dividend,garp,risk",
        "families_passed": 5,
        "fcf_definition_divergence": True,
        "fcf": {
            "fcf_basis_registry": {
                "filing_aligned": 100_600_000.0,
                "screen_ttm": 27_400_000.0,
                "selected_fcf": 100_600_000.0,
                "selected_basis": "filing_aligned",
                "currency": "GBP",
            },
            "currency": "GBP",
        },
    }
    assert dividend_yield_family_fcf_basis_suppressed(ticker="JSG.L", row=snapshot)
    enforced = enforce_dividend_yield_family_in_snapshot(snapshot)
    assert enforced["fcf"]["fcf_basis_registry"]["filing_aligned"] == pytest.approx(
        100_600_000.0,
    )
    assert enforced["fcf"]["fcf_basis_registry"]["screen_ttm"] == pytest.approx(27_400_000.0)
    assert "dividend" not in str(enforced.get("passed_families") or "")
    assert enforced.get("families_passed") == 4


def test_dividend_basis_reconciliation_sets_adjusted_when_filing_diverges():
    """Filing vs screen TTM withdraws dividend credit and caps adjusted one step."""
    from value_investor.scoring.dividend_yield_overlay import (
        apply_dividend_basis_reconciliation_overlay,
        enforce_dividend_yield_family_in_snapshot,
    )

    divergent = {
        "ticker": "MEGP.L",
        "signal": "strong_buy",
        "passed_families": "cheapness,quality,dividend,garp,risk",
        "families_passed": 5,
        "free_cashflow": 25_153_000.0,
        "free_cashflow_screen_ttm": 15_565_750.0,
        "fcf": {
            "filing_aligned": 25_153_000.0,
            "screen_ttm": 15_565_750.0,
            "currency": "GBP",
        },
    }
    still_passing = pd.DataFrame(
        [
            {
                "ticker": "MEGP.L",
                "model_id": model_id,
                "model_name": model_id,
                "passed": True,
                "score": 0.8,
                "reasons": "[]",
                "failed_criteria": "[]",
            }
            for model_id in ("high_dividend", "fcf_yield", "earnings_quality")
        ]
    )
    enriched = enrich_signals_with_dividend_yield_overlay(
        pd.DataFrame([divergent]),
        still_passing,
    )
    assert enriched.iloc[0]["signal"] == "strong_buy"
    assert bool(enriched.iloc[0]["dividend_yield_overlay"]) is False
    assert bool(enriched.iloc[0]["dividend_basis_reconciliation"]) is True
    assert enriched.iloc[0]["adjusted_signal"] == "buy"

    already_capped = dict(divergent)
    already_capped["adjusted_signal"] = "buy"
    triggered, adjusted = apply_dividend_basis_reconciliation_overlay(
        "strong_buy",
        ticker_models=still_passing,
        adjusted_signal="buy",
        row=already_capped,
    )
    assert triggered is True
    assert adjusted == "buy"

    buy_row = dict(divergent)
    buy_row["signal"] = "buy"
    triggered, adjusted = apply_dividend_basis_reconciliation_overlay(
        "buy",
        ticker_models=still_passing,
        row=buy_row,
    )
    assert triggered is True
    assert adjusted == "hold"

    suppressed_models = pd.DataFrame(
        [
            {
                "ticker": "MEGP.L",
                "model_id": "high_dividend",
                "model_name": "High Dividend Yield",
                "passed": False,
                "score": 0.2,
                "reasons": "[]",
                "failed_criteria": (
                    "['Dividend yield suppressed: FCF basis unresolved "
                    "(state filing vs screen TTM and buyback-inclusive cover)']"
                ),
            },
            {
                "ticker": "MEGP.L",
                "model_id": "earnings_quality",
                "model_name": "Earnings Quality",
                "passed": True,
                "score": 0.7,
                "reasons": "[]",
                "failed_criteria": "[]",
            },
        ]
    )
    withdrawn = dict(divergent)
    withdrawn["passed_families"] = "cheapness,quality,garp,risk"
    withdrawn["families_passed"] = 4
    triggered, adjusted = apply_dividend_basis_reconciliation_overlay(
        "strong_buy",
        ticker_models=suppressed_models,
        row=withdrawn,
    )
    assert triggered is True
    assert adjusted == "buy"

    no_dividend = dict(divergent)
    no_dividend["passed_families"] = "cheapness,quality"
    no_credit = pd.DataFrame(
        [
            {
                "ticker": "MEGP.L",
                "model_id": "high_dividend",
                "model_name": "High Dividend Yield",
                "passed": False,
                "score": 0.2,
                "reasons": "[]",
                "failed_criteria": "['yield below threshold']",
            }
        ]
    )
    triggered, adjusted = apply_dividend_basis_reconciliation_overlay(
        "strong_buy",
        ticker_models=no_credit,
        row=no_dividend,
    )
    assert triggered is False
    assert adjusted == "strong_buy"

    agreed = dict(divergent)
    agreed["free_cashflow_screen_ttm"] = 25_153_000.0
    agreed["fcf"] = {
        "filing_aligned": 25_153_000.0,
        "screen_ttm": 25_153_000.0,
        "currency": "GBP",
    }
    triggered, adjusted = apply_dividend_basis_reconciliation_overlay(
        "strong_buy",
        ticker_models=still_passing,
        row=agreed,
    )
    assert triggered is False
    assert adjusted == "strong_buy"

    enforced = enforce_dividend_yield_family_in_snapshot(divergent)
    assert enforced["adjusted_signal"] == "buy"
    assert enforced["dividend_basis_reconciliation"] is True
    assert "dividend" not in str(enforced.get("passed_families") or "")
    assert enforced.get("families_passed") == 4


def test_write_screening_snapshot_jsg_style_strips_dividend_family_credit(tmp_path: Path):
    """Export must not keep dividend family when filing FCF and screen TTM disagree."""
    _jsg_style_research_sources(tmp_path)
    sources = tmp_path / "research" / "JSG.L" / "sources"
    snapshot = {
        "ticker": "JSG.L",
        "signal": "strong_buy",
        "passed_families": "cheapness,quality,dividend,garp,risk",
        "families_passed": 5,
        "free_cashflow": 100_600_000.0,
        "free_cashflow_screen_ttm": 27_400_000.0,
        "key_metrics": {"FCF": 100_600_000.0},
        "market_cap": 2_000_000_000.0,
        "dividend_yield": 0.032,
    }
    write_screening_snapshot(sources, snapshot)
    written = json.loads((sources / "screening_snapshot.json").read_text(encoding="utf-8"))
    assert "dividend" not in str(written.get("passed_families") or "")
    assert written.get("families_passed") == 4
    assert written.get("adjusted_signal") == "buy"
    assert written.get("dividend_basis_reconciliation") is True
    assert written.get("research_prompts") in (None, [])
    assert written.get("fcf_dividend_coverage") in (None, {})
    assert written.get("fcf_dividend_coverage_net") is None
    assert written.get("fcf_dividend_coverage_gross") is None


def test_enrich_screening_snapshot_dividend_dual_fcf_attaches_labelled_coverage():
    from value_investor.scoring.dividend_sustainability_overlay import (
        enrich_screening_snapshot_dividend_dual_fcf_research_prompts,
    )

    snapshot = {
        "ticker": "MEGP.L",
        "passed_families": "cheapness,quality,dividend,garp,risk",
        "fcf_definition_divergence": True,
        "fcf_dividend_coverage_net": 0.84,
        "fcf_dividend_coverage_gross": 1.68,
    }
    enriched = enrich_screening_snapshot_dividend_dual_fcf_research_prompts(snapshot)
    labelled = enriched["fcf_dividend_coverage"]
    assert labelled["statutory_ocf_minus_capex"]["label"] == "Statutory OCF−CapEx"
    assert labelled["statutory_ocf_minus_capex"]["ratio"] == pytest.approx(0.84)
    assert labelled["management_cash_generated_minus_capex"]["ratio"] == pytest.approx(1.68)
    assert enriched["research_prompts"]
    assert "dual fcf/dividend cover" in enriched["research_prompts"][0].lower()


def test_write_screening_snapshot_megp_dividend_dual_cover_with_three_way_conviction_flag(
    tmp_path: Path,
):
    """Dividend-family export keeps labelled dual cover while three-way conviction caps apply."""
    sources = tmp_path / "research" / "MEGP.L" / "sources"
    snapshot = {
        "ticker": "MEGP.L",
        "signal": "buy",
        "conviction_score": 0.8,
        "passed_families": "cheapness,quality,dividend,garp,risk",
        "fcf_definition_divergence": True,
        "fcf_dividend_coverage_net": 0.84,
        "fcf_dividend_coverage_gross": 1.68,
        "fcf_three_way_conviction_overlay": True,
        "profit_to_cash_yoy_decline_pp": 18.0,
        "profit_to_cash_current_pct": 65.0,
        "profit_to_cash_prior_pct": 83.0,
    }
    write_screening_snapshot(sources, snapshot)
    written = json.loads((sources / "screening_snapshot.json").read_text(encoding="utf-8"))
    assert written["fcf_dividend_coverage"]["statutory_ocf_minus_capex"]["ratio"] == pytest.approx(
        0.84
    )
    assert written["fcf_three_way_conviction_overlay"] is True
    assert written["conviction_score"] < 0.8
    assert "dual fcf/dividend cover" in written["research_prompts"][0].lower()


def test_jsg_style_passed_families_does_not_trigger_dual_fcf_dividend_prompt(tmp_path: Path):
    from value_investor.scoring.dividend_sustainability_overlay import (
        enrich_screening_snapshot_dividend_dual_fcf_research_prompts,
    )

    _jsg_style_research_sources(tmp_path)
    snapshot = {
        "ticker": "JSG.L",
        "passed_families": "cheapness,quality,dividend,garp,risk",
        "fcf_definition_divergence": True,
        "free_cashflow": 100_600_000.0,
        "free_cashflow_screen_ttm": 27_400_000.0,
    }
    enriched = enrich_screening_snapshot_dividend_dual_fcf_research_prompts(
        snapshot,
        output_dir=tmp_path,
    )
    assert enriched.get("research_prompts") in (None, [])


def test_suppress_fcf_yield_and_dividend_jsg_style_divergent_bases(tmp_path: Path):
    _jsg_style_research_sources(tmp_path)
    universe = pd.DataFrame(
        [
            {
                "ticker": "JSG.L",
                "free_cashflow": 100_600_000.0,
                "free_cashflow_screen_ttm": 27_400_000.0,
                "market_cap": 2_000_000_000.0,
                "dividend_yield": 0.032,
            }
        ]
    )
    universe = enrich_universe_with_canonical_fcf(universe, tmp_path)
    universe = enrich_universe_with_filing_metrics(universe, tmp_path)
    model_results = pd.DataFrame(
        [
            {
                "ticker": "JSG.L",
                "model_id": "fcf_yield",
                "model_name": "FCF Yield",
                "passed": True,
                "score": 1.0,
                "reasons": "[]",
                "failed_criteria": "[]",
            },
            {
                "ticker": "JSG.L",
                "model_id": "dividend_growth",
                "model_name": "Dividend Growth",
                "passed": True,
                "score": 0.8,
                "reasons": "[]",
                "failed_criteria": "[]",
            },
        ]
    )
    model_results = suppress_fcf_yield_passes(model_results, universe, output_dir=tmp_path)
    model_results = suppress_high_dividend_yield_passes(
        model_results,
        universe,
        output_dir=tmp_path,
    )
    fcf_yield = model_results.loc[model_results["model_id"] == "fcf_yield"].iloc[0]
    dividend = model_results.loc[model_results["model_id"] == "dividend_growth"].iloc[0]
    assert bool(fcf_yield["passed"]) is False
    assert bool(dividend["passed"]) is False
    assert "FCF basis reconciliation" in str(fcf_yield["failed_criteria"])
    assert "Dividend yield suppressed" in str(dividend["failed_criteria"])


def test_hospitality_cyclical_detection_before_cyclical_overlay():
    from value_investor.scoring.cyclical_exposure_overlay import (
        enrich_signals_with_cyclical_exposure_overlay,
    )
    from value_investor.scoring.screening_export_guard import (
        enrich_signals_with_hospitality_cyclical_detection,
        hospitality_cyclical_exposure_detected,
    )

    assert hospitality_cyclical_exposure_detected(
        action_note="Research: Accumulate — HORECA linen rental softness.",
    )
    signals = pd.DataFrame(
        [
            {
                "ticker": "JSG.L",
                "name": "Johnson Service Group PLC",
                "sector": "Industrials",
                "signal": "strong_buy",
                "action_note": "Buy — HORECA linen rental cyclicality noted in research.",
                "passed_families": "cheapness,quality,dividend,garp,risk",
                "interim_eps_decline_pct": 0.05,
                "fcf_dividend_coverage_net": 0.85,
            }
        ]
    )
    model_results = pd.DataFrame(columns=["ticker", "model_id", "passed", "score", "reasons"])
    detected = enrich_signals_with_hospitality_cyclical_detection(signals)
    assert bool(detected.iloc[0]["cyclical_exposure_detected"]) is True
    enriched = enrich_signals_with_cyclical_exposure_overlay(detected, model_results)
    assert bool(enriched.iloc[0]["cyclical_exposure_overlay"]) is True


def test_screen_ttm_from_row_prefers_action_note_when_columns_stale():
    row = pd.Series(
        {
            "free_cashflow": 100_600_000.0,
            "free_cashflow_screen_ttm": 100_600_000.0,
            "action_note": ("Strong Buy | FCF basis mismatch: filing $100.6M | screen TTM $27.4M"),
        }
    )
    assert screen_ttm_from_row(row) == pytest.approx(27_400_000.0)


def test_fcf_yield_unit_fx_error_detected_for_gftu_style_screen():
    from value_investor.scoring.fcf import fcf_yield_unit_fx_error_detected

    market_cap = 12_000_000_000.0
    screen_fcf = 12_000_000.0
    assert fcf_yield_unit_fx_error_detected(
        screen_ttm=screen_fcf,
        market_cap=market_cap,
        filing_aligned=168_300_000.0,
        company_adjusted=205_600_000.0,
        canonical=187_700_000.0,
        filing_currency="GBP",
    )


@pytest.mark.committed_data
def test_enrich_universe_with_canonical_fcf_flags_unit_fx_error(tmp_path: Path):
    from value_investor.scoring.fcf import enrich_universe_with_canonical_fcf

    sources = tmp_path / "research" / "GFTU.L" / "sources"
    sources.mkdir(parents=True)
    write_json(
        sources / "financials_annual.json",
        {
            "cash_flow": {
                "2025": {
                    "Operating Cash Flow": 250_000_000.0,
                    "Capital Expenditure": -60_000_000.0,
                    "Free Cash Flow": 168_300_000.0,
                }
            }
        },
    )
    universe = pd.DataFrame(
        [
            {
                "ticker": "GFTU.L",
                "market_cap": 12_000_000_000.0,
                "free_cashflow": 12_000_000.0,
            }
        ]
    )
    enriched = enrich_universe_with_canonical_fcf(universe, tmp_path)
    row = enriched.iloc[0]
    assert bool(row["fcf_yield_unit_fx_error"]) is True
    assert row["free_cashflow_screen_ttm"] == pytest.approx(12_000_000.0)
    assert row["free_cashflow"] == pytest.approx(168_300_000.0)


def test_enrich_signals_with_fcf_basis_overlay_triggers_on_unit_fx_error():
    from value_investor.scoring.fcf_basis_overlay import enrich_signals_with_fcf_basis_overlay

    signals = pd.DataFrame(
        [
            {
                "ticker": "GFTU.L",
                "signal": "strong_buy",
                "conviction_score": 0.51,
                "fcf_yield_unit_fx_error": True,
                "free_cashflow": 168_300_000.0,
                "free_cashflow_screen_ttm": 12_000_000.0,
            }
        ]
    )
    model_results = pd.DataFrame(
        columns=["ticker", "model_id", "passed", "score", "reasons", "failed_criteria"]
    )
    enriched = enrich_signals_with_fcf_basis_overlay(signals, model_results)
    assert bool(enriched.iloc[0]["fcf_basis_overlay"]) is True
    assert enriched.iloc[0]["adjusted_signal"] == "buy"


def test_fcf_basis_definition_divergence_on_three_way_gftu_bases():
    from value_investor.scoring.fcf import fcf_basis_definition_divergence

    assert fcf_basis_definition_divergence(
        operating_cashflow=None,
        operating_cashflow_gross=None,
        filing_aligned=168_300_000.0,
        screen_ttm=187_700_000.0,
        company_adjusted=205_600_000.0,
        filing_currency="GBP",
    )


def test_builders_merchant_overlays_trigger_for_gftu_style():
    from value_investor.scoring.builders_merchant_overlay import (
        enrich_signals_with_builders_merchant_detection,
    )
    from value_investor.scoring.cash_conversion_overlay import (
        enrich_signals_with_cash_conversion_overlay,
    )
    from value_investor.scoring.cyclical_exposure_overlay import (
        enrich_signals_with_cyclical_exposure_overlay,
    )

    signals = pd.DataFrame(
        [
            {
                "ticker": "GFTU.L",
                "name": "Grafton Group plc",
                "sector": "Industrials",
                "signal": "strong_buy",
                "passed_families": "cheapness,quality,dividend,garp,risk",
                "housing_rmi_cyclical_detected": True,
                "builders_merchant": True,
                "fcf_definition_divergence": True,
                "fcf_divergence_flagged": True,
            }
        ]
    )
    model_results = pd.DataFrame(columns=["ticker", "model_id", "passed", "score", "reasons"])
    detected = enrich_signals_with_builders_merchant_detection(signals)
    assert bool(detected.iloc[0]["builders_merchant"]) is True
    assert bool(detected.iloc[0]["cyclical_exposure_detected"]) is True

    enriched = enrich_signals_with_cash_conversion_overlay(detected, model_results)
    assert bool(enriched.iloc[0]["cash_conversion_overlay"]) is True
    assert enriched.iloc[0]["adjusted_signal"] == "buy"

    enriched = enrich_signals_with_cyclical_exposure_overlay(enriched, model_results)
    assert bool(enriched.iloc[0]["cyclical_exposure_overlay"]) is True


def test_uk_heavyside_gb_cement_tape_triggers_cyclical_overlay(tmp_path: Path):
    from value_investor.scoring.cyclical_exposure_overlay import (
        enrich_signals_with_cyclical_exposure_overlay,
    )
    from value_investor.scoring.uk_heavyside_materials_overlay import (
        cement_output_historic_lows_detected,
        enrich_signals_with_uk_heavyside_detection,
        gb_volume_language_detected,
        heavyside_cyclical_tape_detected,
    )

    filing_text = (
        "LFL revenue decreased 3% driven by lower GB volumes and Ireland deferrals. "
        "Cement volumes were down 5% year on year."
    )
    news_text = (
        "Breedon Steps Up Back British Cement Campaign as UK cement output "
        "reportedly hit historic lows"
    )
    assert gb_volume_language_detected(filing_text)
    assert cement_output_historic_lows_detected(news_text)
    assert heavyside_cyclical_tape_detected(f"{filing_text}\n\n{news_text}")

    sources = tmp_path / "research" / "BREE.L" / "sources"
    bodies = sources / "filings" / "bodies"
    bodies.mkdir(parents=True)
    body_path = bodies / "interim.txt"
    body_path.write_text(filing_text, encoding="utf-8")
    write_json(
        sources / "filings" / "filings_index.json",
        {
            "filings": [
                {
                    "period": "interim",
                    "has_body": True,
                    "body_path": str(body_path),
                }
            ]
        },
    )
    write_json(
        sources / "news_manifest.json",
        {
            "ticker": "BREE.L",
            "articles": [
                {
                    "title": news_text,
                    "summary": news_text,
                }
            ],
        },
    )

    signals = pd.DataFrame(
        [
            {
                "ticker": "BREE.L",
                "name": "Breedon Group plc",
                "sector": "Basic Materials",
                "signal": "strong_buy",
                "passed_families": "cheapness,dividend,garp,risk",
            }
        ]
    )
    model_results = pd.DataFrame(columns=["ticker", "model_id", "passed", "score", "reasons"])
    detected = enrich_signals_with_uk_heavyside_detection(signals, output_dir=tmp_path)
    assert bool(detected.iloc[0]["uk_heavyside_materials"]) is True
    assert bool(detected.iloc[0]["heavyside_cyclical_tape_detected"]) is True
    assert bool(detected.iloc[0]["cyclical_exposure_detected"]) is True

    enriched = enrich_signals_with_cyclical_exposure_overlay(detected, model_results)
    assert bool(enriched.iloc[0]["cyclical_exposure_overlay"]) is True
    assert enriched.iloc[0]["adjusted_signal"] == "buy"


def test_suppress_quality_garp_when_buffett_and_moat_fail():
    from value_investor.scoring.quality_garp_roe_gate import (
        suppress_quality_garp_inconsistent_passes,
    )

    model_results = pd.DataFrame(
        [
            {
                "ticker": "GFTU.L",
                "model_id": "buffett_quality",
                "passed": False,
                "score": 0.2,
                "failed_criteria": "['ROE too low']",
            },
            {
                "ticker": "GFTU.L",
                "model_id": "economic_moat",
                "passed": False,
                "score": 0.25,
                "failed_criteria": "['ROE below 18%']",
            },
            {
                "ticker": "GFTU.L",
                "model_id": "lynch_peg",
                "passed": True,
                "score": 0.7,
                "failed_criteria": "[]",
            },
        ]
    )
    suppressed = suppress_quality_garp_inconsistent_passes(model_results)
    lynch = suppressed[suppressed["model_id"] == "lynch_peg"].iloc[0]
    assert bool(lynch["passed"]) is False


def test_dual_leverage_display_when_yahoo_de_high_and_filing_net_cash():
    from value_investor.scoring.leverage_overlay import dual_leverage_display_triggered

    assert dual_leverage_display_triggered(
        yahoo_de=161.0,
        filing_adjusted_net_debt_gbp=-109_900_000.0,
    )


def test_is_uk_listed_contractor_tolerates_nan_sector_and_name():
    """Library buy-tier health passes pandas NaN sector/name into overlays."""
    import math

    from value_investor.scoring.uk_contractor_overlay import is_uk_listed_contractor

    assert is_uk_listed_contractor("COST.L", "Costain Group PLC", math.nan) is True
    assert is_uk_listed_contractor("COST.L", math.nan, math.nan) is False
    assert is_uk_listed_contractor("COST.L", None, float("nan")) is False
    assert (
        is_uk_listed_contractor(
            "ZZINF.L",
            "Acme Infrastructure Holdings",
            float("nan"),
        )
        is False
    )
    assert (
        is_uk_listed_contractor(
            "ZZINF.L",
            "Acme Infrastructure Holdings",
            "Industrials",
        )
        is True
    )


def test_enrich_universe_with_uk_contractor_adjustments_caps_framework_backlog_growth():
    from value_investor.scoring.uk_contractor_overlay import (
        enrich_universe_with_uk_contractor_adjustments,
    )

    universe = pd.DataFrame(
        [
            {
                "ticker": "ZZCT.L",
                "name": "Costain Group PLC",
                "sector": "Industrials",
                "earnings_growth": 0.22,
                "revenue_growth_filing_pct": -0.16,
            }
        ]
    )
    enriched = enrich_universe_with_uk_contractor_adjustments(universe)
    row = enriched.iloc[0]
    assert bool(row["framework_backlog_growth_suppressed"]) is True
    assert row["earnings_growth"] == pytest.approx(-0.16)
    assert bool(row["uk_contractor"]) is True

"""Regression tests for overlay_refresh gap-fill hooks (companion to overlay_refresh.py)."""

from __future__ import annotations

import importlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pytest

from value_investor.research import gap_fill_sources
from value_investor.storage import read_json, write_json


def _fresh_gap_fill_prepare():
    importlib.reload(gap_fill_sources)
    return gap_fill_sources.prepare_gap_fill_source_pack


def _stub_gap_fill_refetches(*, include_uk_primary: bool = True) -> tuple:
    """Patch noisy gap-fill refetch helpers for isolated gap-fill hook tests."""
    patches = (
        patch(
            "value_investor.research.gap_fill_sources.fetch_alternate_gap_fill_news",
            return_value=[],
        ),
        patch(
            "value_investor.research.gap_fill_sources.fetch_filings_ir_allowlist",
            return_value=[],
        ),
        patch(
            "value_investor.research.gap_fill_sources.refetch_ir_allowlist_filing_bodies",
            return_value={"fetched": 0},
        ),
        patch(
            "value_investor.research.gap_fill_sources.refetch_uk_primary_filing_bodies",
            return_value={"fetched": 0},
        ),
        patch(
            "value_investor.research.gap_fill_sources.refetch_missing_filing_bodies",
            return_value={"fetched": 0, "with_body_after": 0},
        ),
        patch(
            "value_investor.research.gap_fill_sources.attach_screen_run_manifest",
            return_value={"attached": False},
        ),
    )
    if not include_uk_primary:
        patches = tuple(p for p in patches if "refetch_uk_primary_filing_bodies" not in p.attribute)
    return patches


@patch("value_investor.research.filings.refresh_sources_yahoo_cashflow_metrics")
@patch("value_investor.research.sec_companyfacts.refresh_sec_companyfacts_source")
def test_gap_fill_us_catalogue_handoff_prepare_refreshes_sec_companyfacts(
    mock_sec: object,
    mock_yahoo: object,
    tmp_path: Path,
) -> None:
    """eng-20261221-12: T212 catalogue handoffs without market still hydrate SEC FCF."""
    from value_investor.research import gap_fill_sources
    from value_investor.research.overlay_refresh import (
        install_gap_fill_sec_companyfacts_refresh_hook,
    )

    install_gap_fill_sec_companyfacts_refresh_hook()
    mock_sec.return_value = {  # type: ignore[attr-defined]
        "written": True,
        "ticker": "BRK.B",
        "latest_free_cashflow": 1.0,
    }
    mock_yahoo.return_value = {"updated": True, "ticker": "BRK.B"}  # type: ignore[attr-defined]

    stubs = _stub_gap_fill_refetches()
    for stub in stubs:
        stub.start()
    try:
        pack = gap_fill_sources.prepare_gap_fill_source_pack(
            ticker="BRK.B",
            company_name="Berkshire Hathaway Inc.",
            sources_dir=tmp_path,
            open_questions=["FCF bridge vs Yahoo filing_aligned"],
            market=None,
        )
    finally:
        for stub in reversed(stubs):
            stub.stop()

    mock_sec.assert_called_once_with(ticker="BRK.B", sources_dir=tmp_path)  # type: ignore[attr-defined]
    assert pack["sec_companyfacts_refresh"]["written"] is True


@patch("value_investor.research.filings.refresh_sources_yahoo_cashflow_metrics")
@patch("value_investor.research.sec_companyfacts.refresh_sec_companyfacts_source")
def test_gap_fill_us_prepare_refreshes_sec_companyfacts_and_yahoo(
    mock_sec: object,
    mock_yahoo: object,
    tmp_path: Path,
) -> None:
    """eng-20261219-14: US gap-fill must hydrate SEC filed FCF beside Yahoo cash-flow rows."""
    from value_investor.research import gap_fill_sources
    from value_investor.research.overlay_refresh import (
        install_gap_fill_sec_companyfacts_refresh_hook,
    )

    install_gap_fill_sec_companyfacts_refresh_hook()
    mock_sec.return_value = {  # type: ignore[attr-defined]
        "written": True,
        "ticker": "GM",
        "latest_free_cashflow": 2_800_000_000.0,
    }
    mock_yahoo.return_value = {"updated": True, "ticker": "GM"}  # type: ignore[attr-defined]

    stubs = _stub_gap_fill_refetches()
    for stub in stubs:
        stub.start()
    try:
        pack = gap_fill_sources.prepare_gap_fill_source_pack(
            ticker="GM",
            company_name="General Motors",
            sources_dir=tmp_path,
            open_questions=["FCF bridge vs Yahoo filing_aligned"],
            market="sp500",
        )
    finally:
        for stub in reversed(stubs):
            stub.stop()

    # Hook plus inner US filing-body prepare may each refresh SEC facts (order-dependent).
    mock_sec.assert_any_call(ticker="GM", sources_dir=tmp_path)  # type: ignore[attr-defined]
    assert mock_sec.call_count >= 1  # type: ignore[attr-defined]
    mock_yahoo.assert_any_call(ticker="GM", sources_dir=tmp_path)  # type: ignore[attr-defined]
    assert mock_yahoo.call_count >= 1  # type: ignore[attr-defined]
    assert pack["sec_companyfacts_refresh"]["written"] is True
    assert pack["yahoo_cashflow_metrics_refresh"]["updated"] is True

    saved = json.loads((tmp_path / "gap_fill_source_map.json").read_text(encoding="utf-8"))
    assert saved["sec_companyfacts_refresh"]["latest_free_cashflow"] == pytest.approx(
        2_800_000_000.0
    )
    assert "sec_companyfacts_refresh" in saved.get("instructions", "")


@patch("value_investor.research.gap_fill_sources.refetch_uk_primary_filing_bodies")
@patch("value_investor.research.filings.refresh_sources_yahoo_cashflow_metrics")
@patch("value_investor.research.filings.reconcile_filings_index_body_flags")
def test_gap_fill_uk_prepare_refreshes_primary_bodies_and_yahoo(
    mock_reconcile: object,
    mock_yahoo: object,
    mock_uk_refetch: object,
    tmp_path: Path,
) -> None:
    """eng-20261219-10: FTSE gap-fill must deepen UK bodies and screen cash-flow inputs."""
    from value_investor.research import gap_fill_sources
    from value_investor.research.overlay_refresh import (
        install_gap_fill_uk_filing_bodies_refresh_hook,
    )

    install_gap_fill_uk_filing_bodies_refresh_hook()
    mock_uk_refetch.return_value = {  # type: ignore[attr-defined]
        "fetched": 2,
        "with_body_after": 42,
        "note": "refetch_uk_primary_filing_bodies",
    }
    mock_yahoo.return_value = {"updated": True, "ticker": "ALFA.L"}  # type: ignore[attr-defined]
    mock_reconcile.return_value = {"reconciled": 1}  # type: ignore[attr-defined]

    stubs = _stub_gap_fill_refetches(include_uk_primary=False)
    for stub in stubs:
        stub.start()
    try:
        pack = gap_fill_sources.prepare_gap_fill_source_pack(
            ticker="ALFA.L",
            company_name="Alfa Financial Software Holdings PLC",
            sources_dir=tmp_path,
            open_questions=["interim statutory accounts"],
            market="ftse350",
        )
    finally:
        for stub in reversed(stubs):
            stub.stop()

    assert mock_uk_refetch.call_count == 1  # type: ignore[attr-defined]
    mock_yahoo.assert_called_once_with(ticker="ALFA.L", sources_dir=tmp_path)  # type: ignore[attr-defined]
    assert pack["uk_primary_body_refresh"]["fetched"] == 2
    assert pack["yahoo_cashflow_metrics_refresh"]["updated"] is True

    saved = json.loads((tmp_path / "gap_fill_source_map.json").read_text(encoding="utf-8"))
    assert saved["uk_primary_body_refresh"]["with_body_after"] == 42
    assert "uk_primary_body_refresh" in saved.get("instructions", "")


@patch("value_investor.research.filings.reconcile_filings_index_body_flags")
@patch("value_investor.research.filings.refetch_uk_primary_filing_bodies")
@patch("value_investor.research.filings.refresh_sources_yahoo_cashflow_metrics")
@patch("value_investor.research.sec_companyfacts.refresh_sec_companyfacts_source")
def test_gap_fill_uk_prepare_skips_sec_companyfacts_refresh(
    mock_sec: object,
    mock_yahoo: object,
    mock_uk_refetch: object,
    mock_reconcile: object,
    tmp_path: Path,
) -> None:
    from value_investor.research import gap_fill_sources
    from value_investor.research.overlay_refresh import (
        install_gap_fill_sec_companyfacts_refresh_hook,
        install_gap_fill_uk_filing_bodies_refresh_hook,
    )

    install_gap_fill_sec_companyfacts_refresh_hook()
    install_gap_fill_uk_filing_bodies_refresh_hook()
    mock_uk_refetch.return_value = {"fetched": 0}  # type: ignore[attr-defined]
    mock_reconcile.return_value = {}  # type: ignore[attr-defined]
    mock_yahoo.return_value = {"updated": False, "ticker": "ITV.L"}  # type: ignore[attr-defined]
    stubs = _stub_gap_fill_refetches()
    for stub in stubs:
        stub.start()
    try:
        pack = gap_fill_sources.prepare_gap_fill_source_pack(
            ticker="ITV.L",
            company_name="ITV plc",
            sources_dir=tmp_path,
            open_questions=["free cash flow"],
            market="ftse350",
        )
    finally:
        for stub in reversed(stubs):
            stub.stop()

    mock_sec.assert_not_called()  # type: ignore[attr-defined]
    assert "sec_companyfacts_refresh" not in pack
    assert pack.get("yahoo_cashflow_metrics_refresh") is not None


def test_stamp_preserves_fcf_basis_overlay_when_overlay_omits_flag(tmp_path: Path) -> None:
    from value_investor.research.overlay_refresh import stamp_p1_live_inputs

    original = {"ticker": "GM", "fcf_basis_overlay": True, "fcf_definition_divergence": True}
    updated = stamp_p1_live_inputs(original, {"ticker": "GM"}, research_root=None)
    assert updated["fcf_basis_overlay"] is True


def test_refresh_dashboard_bundle_stamps_updated_at_for_ops_freshness(tmp_path: Path) -> None:
    """eng-20261220-08: overlay reconcile must refresh updated_at, not only reports[]."""
    from value_investor.research.overlay_refresh import refresh_dashboard_bundle

    old_run = (datetime.now(UTC) - timedelta(days=9)).isoformat()
    bundle_path = tmp_path / "latest.json"
    write_json(
        bundle_path,
        {
            "run_at": old_run,
            "reports": [
                {
                    "ticker": "AAA.L",
                    "name": "Alpha",
                    "signal": "buy",
                    "models_passed": 8,
                    "model_count": 20,
                    "composite_score": 0.7,
                    "sector_composite_score": 0.6,
                    "families_passed": 3,
                    "data_quality_score": 0.8,
                    "metrics_present": 16,
                    "metrics_total": 20,
                    "weeks_at_signal": 1,
                    "signal_trend": "new",
                    "conviction_score": 0.6,
                    "stability_label": "new",
                    "timing_signal": "neutral",
                    "timing_score": 0.0,
                    "action_note": "",
                    "summary": "",
                    "passed_models": [],
                    "key_metrics": {},
                }
            ],
            "research": [
                {
                    "ticker": "AAA.L",
                    "name": "Alpha",
                    "research_verdict": "accumulate",
                    "research_confidence": 0.7,
                }
            ],
        },
        compact=True,
    )

    assert refresh_dashboard_bundle(bundle_path, output_dir=tmp_path / "output") == 1
    saved = json.loads(bundle_path.read_text(encoding="utf-8"))
    assert saved["run_at"] == old_run
    parsed = datetime.fromisoformat(str(saved["updated_at"]).replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    assert datetime.now(UTC) - parsed < timedelta(minutes=5)


def test_backfill_gate_fields_derives_average_shares_from_xbrl_profit() -> None:
    """eng-20261219-11: profit ÷ EPS fills share counts the vendor omitted on new FY rows."""
    from value_investor.research.overlay_refresh import _backfill_gate_fields_from_xbrl_extract

    financials = {
        "income_statement": {
            "2026": {"Basic EPS": 0.5, "Net Income Common Stockholders": 100.0},
        },
        "fiscal_years_first_fetched": [{"year": "2026"}],
    }
    source = {
        "annual": {
            "2026": {"profit_attributable": 100.0, "basic_eps": 0.5, "currency": "GBP"},
        }
    }
    updated, _ = _backfill_gate_fields_from_xbrl_extract(financials, source)
    row = updated["income_statement"]["2026"]
    assert row["Basic Average Shares"] == pytest.approx(200.0)


@patch("value_investor.research.filings.reconcile_filings_index_body_flags")
@patch("value_investor.research.filings.refetch_uk_primary_filing_bodies")
@patch("value_investor.research.filings.refresh_sources_yahoo_cashflow_metrics")
@patch("value_investor.research.overlay_refresh._refresh_gate_fields_on_sources")
def test_gap_fill_uk_prepare_runs_gate_fields_refresh(
    mock_gate: object,
    mock_yahoo: object,
    mock_uk_refetch: object,
    mock_reconcile: object,
    tmp_path: Path,
) -> None:
    """eng-20261219-11: UK gap-fill must hydrate gate-read rows after source pack prep."""
    from value_investor.research import gap_fill_sources
    from value_investor.research.overlay_refresh import (
        install_gap_fill_sec_companyfacts_refresh_hook,
    )

    install_gap_fill_sec_companyfacts_refresh_hook()
    mock_uk_refetch.return_value = {"fetched": 0}  # type: ignore[attr-defined]
    mock_reconcile.return_value = {}  # type: ignore[attr-defined]
    mock_yahoo.return_value = {"updated": False}  # type: ignore[attr-defined]
    mock_gate.return_value = {  # type: ignore[attr-defined]
        "skipped": False,
        "gap_before": {"latest_year": "2026", "missing": ["average_shares"]},
        "gap_after": None,
    }

    stubs = _stub_gap_fill_refetches()
    for stub in stubs:
        stub.start()
    try:
        pack = gap_fill_sources.prepare_gap_fill_source_pack(
            ticker="ASHM.L",
            company_name="Ashmore Group",
            sources_dir=tmp_path,
            open_questions=["average shares on latest fiscal year"],
            market="ftse350",
        )
    finally:
        for stub in reversed(stubs):
            stub.stop()

    mock_gate.assert_called_once()  # type: ignore[attr-defined]
    assert pack["gate_fields_refresh"]["gap_after"] is None


def test_annual_income_decline_revenue_gap_detects_asx_eps_only_latest_fy() -> None:
    """eng-20261229-05: latest FY EPS-only rows block decline revenue YoY without gate_fields."""
    from value_investor.research.overlay_refresh import _annual_income_decline_revenue_gap

    financials = {
        "income_statement": {
            "2024": {"Operating Revenue": 172_991_000.0, "Diluted EPS": 0.0289},
            "2025": {"Diluted EPS": 0.0539, "Basic Average Shares": 604_701_773.0},
        }
    }
    assert _annual_income_decline_revenue_gap(financials) == {
        "why": "revenue_yoy_not_evaluable",
    }


def test_annual_income_decline_revenue_gap_cleared_when_revenue_label_unified() -> None:
    """eng-20270101-06 / 106863a1d493d9f9: coerce aligns FY labels before decline _select_series."""
    from value_investor.research.overlay_refresh import _annual_income_decline_revenue_gap

    financials = {
        "income_statement": {
            "2024": {"Operating Revenue": 172_991_000.0},
            "2025": {"Total Revenue": 150_000_000.0, "Diluted EPS": 0.0539},
        }
    }
    assert _annual_income_decline_revenue_gap(financials) is None


@patch("value_investor.ftse_statement_fetch.fetch_one_annual_statement")
def test_refresh_annual_income_decline_fetches_yahoo_when_merge_insufficient(
    mock_fetch: object,
    tmp_path: Path,
) -> None:
    """eng-20261229-05 / 106863a1d493d9f9: gap-closure must refetch ASX annual revenue rows."""
    from value_investor.research.overlay_refresh import _refresh_annual_income_decline_on_sources

    sources_dir = tmp_path / "sources"
    sources_dir.mkdir()
    write_json(
        sources_dir / "financials_annual.json",
        {
            "ticker": "ALK.AX",
            "income_statement": {
                "2024": {"Operating Revenue": 172_991_000.0},
                "2025": {"Diluted EPS": 0.0539},
            },
        },
        compact=True,
    )

    def _write_revenue(ticker: str, *, sources_dir: Path | None = None, **_: object):
        from value_investor.ftse_statement_fetch import StatementFetch

        payload = {
            "ticker": ticker,
            "income_statement": {
                "2024": {"Operating Revenue": 172_991_000.0, "Diluted EPS": 0.0289},
                "2025": {"Total Revenue": 150_000_000.0, "Diluted EPS": 0.0539},
            },
        }
        path = Path(sources_dir) / "financials_annual.json"
        write_json(path, payload, compact=True)
        return StatementFetch(ticker=ticker, payload=payload, written=path, dry_run=False)

    mock_fetch.side_effect = _write_revenue  # type: ignore[attr-defined]

    result = _refresh_annual_income_decline_on_sources(ticker="ALK.AX", sources_dir=sources_dir)
    assert result.get("skipped") is False
    assert result["gap_before"]["why"] == "revenue_yoy_not_evaluable"
    assert result["gap_after"] is None
    mock_fetch.assert_called_once()  # type: ignore[attr-defined]


@patch("value_investor.research.overlay_refresh._refresh_annual_income_decline_on_sources")
@patch("value_investor.research.overlay_refresh._refresh_gate_fields_on_sources")
def test_gap_fill_asx_prepare_runs_annual_income_decline_refresh(
    mock_gate: object,
    mock_annual_income: object,
    tmp_path: Path,
) -> None:
    """eng-20261229-05: ASX gap-fill must run annual-income refresh when gate_fields skip."""
    from value_investor.research.overlay_refresh import (
        install_gap_fill_sec_companyfacts_refresh_hook,
    )

    install_gap_fill_sec_companyfacts_refresh_hook()
    mock_gate.return_value = {"skipped": True, "note": "no_gate_field_gap", "ticker": "PMV.AX"}  # type: ignore[attr-defined]
    mock_annual_income.return_value = {  # type: ignore[attr-defined]
        "skipped": False,
        "ticker": "PMV.AX",
        "gap_before": {"why": "revenue_yoy_not_evaluable"},
        "gap_after": None,
        "note": "annual_income_decline_refresh",
    }

    stubs = _stub_gap_fill_refetches()
    for stub in stubs:
        stub.start()
    try:
        pack = gap_fill_sources.prepare_gap_fill_source_pack(
            ticker="PMV.AX",
            company_name="Premier Investments",
            sources_dir=tmp_path,
            open_questions=["decline_verdict revenue YoY"],
            market="asx200",
        )
    finally:
        for stub in reversed(stubs):
            stub.stop()

    mock_annual_income.assert_called_once()  # type: ignore[attr-defined]
    assert pack["annual_income_decline_refresh"]["gap_after"] is None


@patch("value_investor.research.overlay_refresh._refresh_annual_income_decline_on_sources")
@patch("value_investor.research.overlay_refresh._refresh_gate_fields_on_sources")
def test_gap_fill_euro_prepare_runs_annual_income_decline_refresh(
    mock_gate: object,
    mock_annual_income: object,
    tmp_path: Path,
) -> None:
    """eng-20270101-06 / 106863a1d493d9f9: euro_depth OIZ.IR needs Yahoo annual refresh too."""
    from value_investor.research.overlay_refresh import (
        install_gap_fill_sec_companyfacts_refresh_hook,
    )

    install_gap_fill_sec_companyfacts_refresh_hook()
    mock_gate.return_value = {"skipped": True, "note": "no_gate_field_gap", "ticker": "OIZ.IR"}  # type: ignore[attr-defined]
    mock_annual_income.return_value = {  # type: ignore[attr-defined]
        "skipped": False,
        "ticker": "OIZ.IR",
        "gap_before": {"why": "revenue_yoy_not_evaluable"},
        "gap_after": None,
        "note": "annual_income_decline_refresh",
        "synced_library_financials": True,
    }

    stubs = _stub_gap_fill_refetches()
    for stub in stubs:
        stub.start()
    try:
        pack = gap_fill_sources.prepare_gap_fill_source_pack(
            ticker="OIZ.IR",
            company_name="Origin Enterprises",
            sources_dir=tmp_path,
            open_questions=["decline_verdict revenue YoY"],
            market="euro_depth",
        )
    finally:
        for stub in reversed(stubs):
            stub.stop()

    mock_annual_income.assert_called_once()  # type: ignore[attr-defined]
    assert pack["annual_income_decline_refresh"]["gap_after"] is None


@patch("value_investor.research.overlay_refresh._sync_gap_fill_financials_to_library")
@patch("value_investor.ftse_statement_fetch.fetch_one_annual_statement")
def test_refresh_annual_income_decline_syncs_library_financials_when_newer(
    mock_fetch: object,
    mock_sync: object,
    tmp_path: Path,
) -> None:
    """eng-20270101-06: gap-closure should copy thickened annual income onto the library shard."""
    from value_investor.ftse_statement_fetch import StatementFetch
    from value_investor.research.overlay_refresh import (
        install_gap_fill_sec_companyfacts_refresh_hook,
    )

    isolated = tmp_path / "isolated" / "sources"
    isolated.mkdir(parents=True)
    write_json(
        isolated / "financials_annual.json",
        {
            "ticker": "ALK.AX",
            "income_statement": {
                "2024": {"Operating Revenue": 172_991_000.0},
                "2025": {"Diluted EPS": 0.0539},
            },
        },
        compact=True,
    )

    def _write_revenue(ticker: str, *, sources_dir: Path | None = None, **_: object):
        payload = {
            "ticker": ticker,
            "income_statement": {
                "2024": {"Operating Revenue": 172_991_000.0, "Diluted EPS": 0.0289},
                "2025": {"Total Revenue": 150_000_000.0, "Diluted EPS": 0.0539},
            },
        }
        path = Path(sources_dir) / "financials_annual.json"
        write_json(path, payload, compact=True)
        return StatementFetch(ticker=ticker, payload=payload, written=path, dry_run=False)

    mock_fetch.side_effect = _write_revenue  # type: ignore[attr-defined]
    mock_sync.return_value = True  # type: ignore[attr-defined]

    install_gap_fill_sec_companyfacts_refresh_hook()
    mock_gate = patch(
        "value_investor.research.overlay_refresh._refresh_gate_fields_on_sources",
        return_value={"skipped": True, "note": "no_gate_field_gap", "ticker": "ALK.AX"},
    )
    stubs = _stub_gap_fill_refetches()
    for stub in stubs:
        stub.start()
    mock_gate.start()
    try:
        pack = gap_fill_sources.prepare_gap_fill_source_pack(
            ticker="ALK.AX",
            company_name="Alkane Resources",
            sources_dir=isolated,
            open_questions=["decline_verdict revenue YoY"],
            market="asx200",
        )
    finally:
        mock_gate.stop()
        for stub in reversed(stubs):
            stub.stop()

    mock_sync.assert_called_once()  # type: ignore[attr-defined]
    assert pack["annual_income_decline_refresh"]["synced_library_financials"] is True
    assert pack["annual_income_decline_refresh"]["gap_after"] is None


def test_gap_fill_market_bucket_infers_euro_from_yahoo_suffix() -> None:
    """T212 catalogue ingest often omits library market; suffix must select euro deepen."""
    from value_investor.research.overlay_refresh import _gap_fill_market_bucket

    assert _gap_fill_market_bucket(None, "SAP.DE") == "euro"
    assert _gap_fill_market_bucket("", "ABI.BR") == "euro"
    assert _gap_fill_market_bucket(None, "NESN.SW") == "euro"
    assert _gap_fill_market_bucket(None, "AAA.L") == "uk"


def test_gap_fill_market_bucket_infers_us_class_share_for_t212_handoff() -> None:
    """eng-20261221-12: dotted US class shares must hit SEC gap-fill when market is unset."""
    from value_investor.research.overlay_refresh import _gap_fill_market_bucket

    assert _gap_fill_market_bucket(None, "BRK.B") == "us"
    assert _gap_fill_market_bucket(None, "BF-B") == "us"


def test_gap_fill_euro_catalogue_handoff_requires_unset_market() -> None:
    from value_investor.research.overlay_refresh import _gap_fill_euro_catalogue_handoff

    assert _gap_fill_euro_catalogue_handoff(None, "SAP.DE") is True
    assert _gap_fill_euro_catalogue_handoff("", "ABI.BR") is True
    assert _gap_fill_euro_catalogue_handoff("euro_depth", "SHELL.AS") is False


def test_gap_fill_euro_filing_bodies_eligible_covers_library_and_catalogue() -> None:
    """eng-20261221-08: euro_depth ingest loop must deepen bodies when market is set."""
    from value_investor.research.overlay_refresh import _gap_fill_euro_filing_bodies_eligible

    assert _gap_fill_euro_filing_bodies_eligible(None, "SAP.DE") is True
    assert _gap_fill_euro_filing_bodies_eligible("euro_depth", "IFX.DE") is True
    assert _gap_fill_euro_filing_bodies_eligible("ftse350", "ALFA.L") is False
    assert _gap_fill_euro_filing_bodies_eligible(None, "AAA.L") is False


def test_gap_fill_retry_uk_primary_body_refresh_when_prepare_thin() -> None:
    """eng-20261221-11: gap-closure must retry UK bodies when prepare fetched zero."""
    from value_investor.research.overlay_refresh import _gap_fill_retry_uk_primary_body_refresh

    assert _gap_fill_retry_uk_primary_body_refresh({"ch_refetch": {}, "body_refetch": {}}) is True
    assert (
        _gap_fill_retry_uk_primary_body_refresh({"ch_refetch": {}, "body_refetch": {"fetched": 0}})
        is True
    )
    assert (
        _gap_fill_retry_uk_primary_body_refresh({"ch_refetch": {}, "body_refetch": {"fetched": 2}})
        is False
    )
    assert _gap_fill_retry_uk_primary_body_refresh(
        {
            "ch_refetch": {},
            "body_refetch": {
                "fetched": 2,
                "note": "library_cold_filing_bodies_hydrate",
            },
        }
    )
    assert _gap_fill_retry_uk_primary_body_refresh({}) is True


@pytest.mark.parametrize(
    "hydrate_note",
    [
        "library_cold_and_universe_archive_body_hydrate",
        "universe_archive_filing_bodies_hydrate",
        "gap_fill_universe_archive_filing_bodies_hydrate",
    ],
)
def test_gap_fill_retry_uk_primary_after_archive_hydrate_only(hydrate_note: str) -> None:
    """eng-20261228-04 / b5ab3b2028c26f3e: archive/cold hydrate must not skip UK primary."""
    from value_investor.research.overlay_refresh import _gap_fill_retry_uk_primary_body_refresh

    assert _gap_fill_retry_uk_primary_body_refresh(
        {
            "ch_refetch": {},
            "body_refetch": {"fetched": 2, "note": hydrate_note},
        }
    )


def test_gap_fill_retry_euro_primary_after_combined_archive_hydrate() -> None:
    """eng-20261228-04: missed ingest-loop cron must not block euro primary on hydrate."""
    from value_investor.research.overlay_refresh import _gap_fill_retry_euro_primary_body_refresh

    assert _gap_fill_retry_euro_primary_body_refresh(
        {
            "body_refetch": {
                "fetched": 3,
                "note": "library_cold_and_universe_archive_body_hydrate",
            }
        }
    )


@pytest.mark.parametrize(
    ("refresh_key", "ladder_note", "ticker"),
    [
        ("asx_exchange_body_refresh", "refetch_asx_exchange_filing_bodies", "NEM.AX"),
        ("tsx_exchange_body_refresh", "refetch_tsx_exchange_filing_bodies", "MRU.TO"),
        ("asia_exchange_body_refresh", "refetch_asia_exchange_filing_bodies", "1109.HK"),
    ],
)
def test_gap_fill_retry_exchange_ladder_after_partial_prepare_with_empty_ch_stub(
    refresh_key: str,
    ladder_note: str,
    ticker: str,
) -> None:
    """eng-20261229-09 / 7440e074b2d9fd6d: cron quota thin packs must not skip exchange ladder."""
    from value_investor.research.overlay_refresh import (
        _gap_fill_retry_exchange_filing_bodies_refresh,
    )

    thin_prepare = {
        "ch_refetch": {},
        "body_refetch": {
            "fetched": 2,
            "note": "refetch_missing_filing_bodies",
            "ticker": ticker,
        },
    }
    assert _gap_fill_retry_exchange_filing_bodies_refresh(
        thin_prepare,
        ladder_note=ladder_note,
        refresh_key=refresh_key,
    )
    assert not _gap_fill_retry_exchange_filing_bodies_refresh(
        {
            **thin_prepare,
            "body_refetch": {**thin_prepare["body_refetch"], "note": ladder_note},
        },
        ladder_note=ladder_note,
        refresh_key=refresh_key,
    )


def test_gap_fill_retry_us_exchange_body_refresh_after_partial_prepare() -> None:
    """eng-20261222-07 / a53db6458ccfa100: partial missing refetch must not skip EDGAR ladder."""
    from value_investor.research.overlay_refresh import _gap_fill_retry_us_exchange_body_refresh

    assert _gap_fill_retry_us_exchange_body_refresh(
        {"ch_refetch": {}, "body_refetch": {"fetched": 4, "with_body_after": 12}}
    )
    assert not _gap_fill_retry_us_exchange_body_refresh(
        {
            "ch_refetch": {},
            "body_refetch": {
                "fetched": 2,
                "note": "refetch_us_exchange_filing_bodies",
            },
        }
    )
    assert not _gap_fill_retry_us_exchange_body_refresh(
        {"ch_refetch": {"fetched": 2}, "body_refetch": {"fetched": 3}}
    )


@patch("value_investor.research.gap_fill_sources.refetch_uk_primary_filing_bodies")
@patch("value_investor.research.filings.refetch_uk_primary_filing_bodies")
@patch("value_investor.research.filings.refresh_sources_yahoo_cashflow_metrics")
@patch("value_investor.research.filings.reconcile_filings_index_body_flags")
def test_gap_fill_uk_prepare_retries_primary_bodies_when_prepare_thin(
    mock_reconcile: object,
    mock_yahoo: object,
    mock_hook_uk_refetch: object,
    mock_prepare_uk_refetch: object,
    tmp_path: Path,
) -> None:
    """eng-20261221-11: library ladder gap-fill hooks deepen bodies after a 0-fetch pack."""
    from value_investor.research import gap_fill_sources
    from value_investor.research.overlay_refresh import (
        install_gap_fill_uk_filing_bodies_refresh_hook,
    )

    install_gap_fill_uk_filing_bodies_refresh_hook()
    mock_prepare_uk_refetch.return_value = {"fetched": 0, "companies_house": {}}  # type: ignore[attr-defined]
    mock_hook_uk_refetch.return_value = {  # type: ignore[attr-defined]
        "fetched": 3,
        "with_body_after": 11,
        "note": "refetch_uk_primary_filing_bodies",
    }
    mock_yahoo.return_value = {"updated": True, "ticker": "BTRW.L"}  # type: ignore[attr-defined]
    mock_reconcile.return_value = {"reconciled": 1}  # type: ignore[attr-defined]

    stubs = _stub_gap_fill_refetches(include_uk_primary=False)
    for stub in stubs:
        stub.start()
    try:
        pack = gap_fill_sources.prepare_gap_fill_source_pack(
            ticker="BTRW.L",
            company_name="Barratt Redrow plc",
            sources_dir=tmp_path,
            open_questions=["annual report bodies"],
            market="ftse350",
        )
    finally:
        for stub in reversed(stubs):
            stub.stop()

    mock_hook_uk_refetch.assert_called_once()  # type: ignore[attr-defined]
    assert pack["uk_primary_body_refresh"]["fetched"] == 3
    assert pack["body_refetch"]["fetched"] == 3


@patch("value_investor.research.filings.refresh_sources_yahoo_cashflow_metrics")
@patch("value_investor.research.filings.refetch_euro_filings_primary_bodies")
def test_gap_fill_euro_prepare_refreshes_primary_bodies_without_market(
    mock_euro: object,
    mock_yahoo: object,
    tmp_path: Path,
) -> None:
    """eng-20261221-13: catalogue handoff gap-fill must deepen euro bodies when market is unset."""
    from value_investor.research import gap_fill_sources
    from value_investor.research.overlay_refresh import (
        install_gap_fill_euro_filing_bodies_refresh_hook,
    )

    install_gap_fill_euro_filing_bodies_refresh_hook()
    mock_euro.return_value = {  # type: ignore[attr-defined]
        "fetched": 3,
        "with_body_after": 5,
        "note": "refetch_euro_filings_primary_bodies",
    }
    mock_yahoo.return_value = {"updated": True, "ticker": "SAP.DE"}  # type: ignore[attr-defined]

    stubs = _stub_gap_fill_refetches()
    for stub in stubs:
        stub.start()
    try:
        pack = gap_fill_sources.prepare_gap_fill_source_pack(
            ticker="SAP.DE",
            company_name="SAP SE",
            sources_dir=tmp_path,
            open_questions=["annual statutory filing bodies"],
            market=None,
        )
    finally:
        for stub in reversed(stubs):
            stub.stop()

    mock_euro.assert_called_once()  # type: ignore[attr-defined]
    mock_yahoo.assert_called_once_with(ticker="SAP.DE", sources_dir=tmp_path)  # type: ignore[attr-defined]
    assert pack["euro_primary_body_refresh"]["fetched"] == 3

    saved = json.loads((tmp_path / "gap_fill_source_map.json").read_text(encoding="utf-8"))
    assert saved["euro_primary_body_refresh"]["with_body_after"] == 5
    assert "euro_primary_body_refresh" in saved.get("instructions", "")


@patch("value_investor.research.filings.refresh_sources_yahoo_cashflow_metrics")
@patch("value_investor.research.filings.refetch_euro_filings_primary_bodies")
def test_gap_fill_euro_depth_prepare_retries_primary_bodies_when_prepare_thin(
    mock_euro: object,
    mock_yahoo: object,
    tmp_path: Path,
) -> None:
    """eng-20261221-08: euro_depth gap-fill hooks deepen bodies after a thin prepare pack."""
    from value_investor.research import gap_fill_sources
    from value_investor.research.overlay_refresh import (
        install_gap_fill_euro_filing_bodies_refresh_hook,
    )

    install_gap_fill_euro_filing_bodies_refresh_hook()
    mock_euro.return_value = {  # type: ignore[attr-defined]
        "fetched": 2,
        "with_body_after": 6,
        "note": "refetch_euro_filings_primary_bodies",
    }
    mock_yahoo.return_value = {"updated": True, "ticker": "IFX.DE"}  # type: ignore[attr-defined]

    stubs = _stub_gap_fill_refetches()
    for stub in stubs:
        stub.start()
    try:
        pack = gap_fill_sources.prepare_gap_fill_source_pack(
            ticker="IFX.DE",
            company_name="Infineon Technologies AG",
            sources_dir=tmp_path,
            open_questions=["ESEF annual statutory filing bodies"],
            market="euro_depth",
        )
    finally:
        for stub in reversed(stubs):
            stub.stop()

    mock_euro.assert_called_once()  # type: ignore[attr-defined]
    assert pack["euro_primary_body_refresh"]["fetched"] == 2
    assert pack["body_refetch"]["fetched"] == 2


@patch("value_investor.research.filings.refresh_sources_yahoo_cashflow_metrics")
@patch("value_investor.research.filings.refetch_euro_filings_primary_bodies")
def test_gap_fill_euro_depth_skips_refetch_when_prepare_already_fetched_bodies(
    mock_euro: object,
    mock_yahoo: object,
    tmp_path: Path,
) -> None:
    """eng-20261221-08: do not overwrite body_refetch when prepare already hydrated bodies."""
    from value_investor.research import gap_fill_sources
    from value_investor.research.overlay_refresh import (
        install_gap_fill_euro_filing_bodies_refresh_hook,
    )

    install_gap_fill_euro_filing_bodies_refresh_hook()
    mock_yahoo.return_value = {"updated": False, "ticker": "BN.PA"}  # type: ignore[attr-defined]

    stubs = _stub_gap_fill_refetches()
    patches = stubs + (
        patch(
            "value_investor.research.gap_fill_sources.refetch_missing_filing_bodies",
            return_value={"fetched": 4, "with_body_after": 8},
        ),
    )
    for stub in patches:
        stub.start()
    try:
        pack = gap_fill_sources.prepare_gap_fill_source_pack(
            ticker="BN.PA",
            company_name="Danone SA",
            sources_dir=tmp_path,
            open_questions=["filing bodies"],
            market="euro_depth",
        )
    finally:
        for stub in reversed(patches):
            stub.stop()

    mock_euro.assert_not_called()  # type: ignore[attr-defined]
    assert pack["euro_primary_body_refresh"]["fetched"] == 4
    assert pack["body_refetch"]["fetched"] == 4


def test_gap_fill_retry_euro_primary_body_refresh_after_ir_allowlist_only() -> None:
    """eng-20261225-01: IR-only prepare must still run euro primary on gap-closure."""
    from value_investor.research.overlay_refresh import _gap_fill_retry_euro_primary_body_refresh

    assert _gap_fill_retry_euro_primary_body_refresh(
        {
            "body_refetch": {
                "fetched": 1,
                "note": "refetch_ir_allowlist_filing_bodies",
            }
        }
    )
    assert not _gap_fill_retry_euro_primary_body_refresh(
        {
            "body_refetch": {
                "fetched": 4,
                "note": "refetch_missing_filing_bodies",
            }
        },
        market="euro_depth",
        ticker="BN.PA",
    )
    assert not _gap_fill_retry_euro_primary_body_refresh(
        {
            "body_refetch": {
                "fetched": 3,
                "note": "refetch_euro_filings_primary_bodies",
            }
        }
    )


def test_gap_fill_retry_euro_primary_after_partial_missing_on_catalogue_handoff() -> None:
    """eng-20261230-03 / 9a35e3633b34cb6f: T212 deepen must run euro primary after thin missing refetch."""
    from value_investor.research.overlay_refresh import _gap_fill_retry_euro_primary_body_refresh

    thin_missing = {
        "body_refetch": {
            "fetched": 2,
            "note": "refetch_missing_filing_bodies",
            "ticker": "GIMB.BR",
        }
    }
    assert _gap_fill_retry_euro_primary_body_refresh(
        thin_missing,
        market=None,
        ticker="GIMB.BR",
    )


@patch("value_investor.research.filings.refresh_sources_yahoo_cashflow_metrics")
@patch("value_investor.research.filings.refetch_euro_filings_primary_bodies")
def test_gap_fill_euro_catalogue_handoff_retries_primary_after_partial_missing_prepare(
    mock_euro: object,
    mock_yahoo: object,
    tmp_path: Path,
) -> None:
    """eng-20261230-03: catalogue handoff gap-fill deepens euro bodies when prepare only missing-refetch."""
    from value_investor.research import gap_fill_sources
    from value_investor.research.overlay_refresh import (
        install_gap_fill_euro_filing_bodies_refresh_hook,
    )

    install_gap_fill_euro_filing_bodies_refresh_hook()
    mock_euro.return_value = {  # type: ignore[attr-defined]
        "fetched": 2,
        "with_body_after": 4,
        "note": "refetch_euro_filings_primary_bodies",
    }
    mock_yahoo.return_value = {"updated": True, "ticker": "GIMB.BR"}  # type: ignore[attr-defined]

    stubs = _stub_gap_fill_refetches()
    patches = stubs + (
        patch(
            "value_investor.research.gap_fill_sources.refetch_missing_filing_bodies",
            return_value={
                "fetched": 1,
                "with_body_after": 1,
                "note": "refetch_missing_filing_bodies",
            },
        ),
    )
    for stub in patches:
        stub.start()
    try:
        pack = gap_fill_sources.prepare_gap_fill_source_pack(
            ticker="GIMB.BR",
            company_name="Gimbernat SA",
            sources_dir=tmp_path,
            open_questions=["ESEF annual statutory filing bodies"],
            market=None,
        )
    finally:
        for stub in reversed(patches):
            stub.stop()

    mock_euro.assert_called_once()  # type: ignore[attr-defined]
    assert pack["euro_primary_body_refresh"]["fetched"] == 2
    assert pack["body_refetch"]["fetched"] == 2


@patch("value_investor.research.filings.reconcile_filings_index_body_flags")
@patch("value_investor.research.filings.refresh_sources_yahoo_cashflow_metrics")
@patch("value_investor.research.filings.refetch_euro_filings_primary_bodies")
def test_gap_fill_dax_prepare_retries_euro_primary_after_ir_only(
    mock_euro: object,
    mock_yahoo: object,
    mock_reconcile: object,
    tmp_path: Path,
) -> None:
    """eng-20261225-01 / ec5ef90c826457a0: dax gap-fill deepens after thin IR prepare (DTE.DE)."""
    from value_investor.research import gap_fill_sources
    from value_investor.research.overlay_refresh import (
        install_gap_fill_euro_filing_bodies_refresh_hook,
    )

    install_gap_fill_euro_filing_bodies_refresh_hook()
    mock_euro.return_value = {  # type: ignore[attr-defined]
        "fetched": 3,
        "with_body_after": 4,
        "note": "refetch_euro_filings_primary_bodies",
    }
    mock_yahoo.return_value = {"updated": True, "ticker": "DTE.DE"}  # type: ignore[attr-defined]
    mock_reconcile.return_value = {"reconciled": 1}  # type: ignore[attr-defined]

    stubs = _stub_gap_fill_refetches()
    patches = stubs + (
        patch(
            "value_investor.research.gap_fill_sources.fetch_filings_ir_allowlist",
            return_value=[{"url": "https://report.telekom.com/annual-report-2025/x.pdf"}],
        ),
        patch(
            "value_investor.research.gap_fill_sources.refetch_ir_allowlist_filing_bodies",
            return_value={
                "fetched": 1,
                "note": "refetch_ir_allowlist_filing_bodies",
            },
        ),
    )
    for stub in patches:
        stub.start()
    try:
        pack = gap_fill_sources.prepare_gap_fill_source_pack(
            ticker="DTE.DE",
            company_name="Deutsche Telekom AG",
            sources_dir=tmp_path,
            open_questions=["annual statutory filing bodies"],
            market="dax",
        )
    finally:
        for stub in reversed(patches):
            stub.stop()

    mock_euro.assert_called_once()  # type: ignore[attr-defined]
    assert pack["euro_primary_body_refresh"]["fetched"] == 3
    assert pack["body_refetch"]["fetched"] == 3


def test_committed_dir_library_context_parses_shard_path() -> None:
    from value_investor.research.overlay_refresh import _committed_dir_library_context

    root, market = _committed_dir_library_context(
        Path("docs/data/library/markets/cac40/screen/research")
    )
    assert market == "cac40"
    assert root is not None and root.name == "library"


def test_load_research_documents_unions_sibling_library_home_memo(tmp_path: Path) -> None:
    """eng-20261225-01: cac40 overlay refresh must see euro_stoxx50 memo home (TTE.PA)."""
    from value_investor.research.document import ResearchDocument
    from value_investor.research.overlay_refresh import _load_research_documents

    library = tmp_path / "docs" / "data" / "library"
    home = library / "markets" / "euro_stoxx50" / "screen" / "research" / "TTE.PA"
    home.mkdir(parents=True)
    write_json(
        home / "research.json",
        ResearchDocument(
            ticker="TTE.PA",
            name="TotalEnergies SE",
            signal="strong_buy",
            version=2,
            created_at="2026-12-01T00:00:00+00:00",
            updated_at="2026-12-20T00:00:00+00:00",
            mode="structured_verdict_update",
            research_verdict="accumulate",
            research_risk_level="medium",
            research_confidence=0.7,
        ).to_dict(),
        compact=True,
    )
    committed = library / "markets" / "cac40" / "screen" / "research"
    committed.mkdir(parents=True)
    docs = _load_research_documents(
        tmp_path / "output",
        {"reports": [{"ticker": "TTE.PA", "signal": "strong_buy"}]},
        committed_dir=committed,
    )
    assert len(docs) == 1
    assert docs[0].research_verdict == "accumulate"


@patch("value_investor.research.filings.refresh_sources_yahoo_cashflow_metrics")
@patch("value_investor.research.overlay_refresh._refetch_asx_exchange_filing_bodies")
def test_gap_fill_asx_prepare_retries_announcement_bodies_when_prepare_thin(
    mock_asx: object,
    mock_yahoo: object,
    tmp_path: Path,
) -> None:
    """eng-20261221-07: asx200 gap-fill hooks deepen announcement bodies after thin prepare."""
    from value_investor.research import gap_fill_sources
    from value_investor.research.overlay_refresh import (
        install_gap_fill_asx_filing_bodies_refresh_hook,
    )

    install_gap_fill_asx_filing_bodies_refresh_hook()
    mock_asx.return_value = {  # type: ignore[attr-defined]
        "fetched": 4,
        "with_body_after": 7,
        "note": "refetch_asx_exchange_filing_bodies",
        "ticker": "NEM.AX",
    }
    mock_yahoo.return_value = {"updated": True, "ticker": "NEM.AX"}  # type: ignore[attr-defined]

    stubs = _stub_gap_fill_refetches()
    for stub in stubs:
        stub.start()
    try:
        pack = gap_fill_sources.prepare_gap_fill_source_pack(
            ticker="NEM.AX",
            company_name="Newmont Corporation",
            sources_dir=tmp_path,
            open_questions=["ASX annual report announcement bodies"],
            market="asx200",
        )
    finally:
        for stub in reversed(stubs):
            stub.stop()

    mock_asx.assert_called_once()  # type: ignore[attr-defined]
    assert pack["asx_exchange_body_refresh"]["fetched"] == 4
    assert pack["body_refetch"]["fetched"] == 4

    saved = json.loads((tmp_path / "gap_fill_source_map.json").read_text(encoding="utf-8"))
    assert saved["asx_exchange_body_refresh"]["with_body_after"] == 7
    assert "asx_exchange_body_refresh" in saved.get("instructions", "")


@patch("value_investor.research.filings.refresh_sources_yahoo_cashflow_metrics")
@patch("value_investor.research.overlay_refresh._refetch_tsx_exchange_filing_bodies")
def test_gap_fill_tsx_prepare_retries_exchange_bodies_when_prepare_thin(
    mock_tsx: object,
    mock_yahoo: object,
    tmp_path: Path,
) -> None:
    """eng-20261229-06 / afa8f40f7e8d96df: tsx60 gap-fill must deepen filing bodies."""
    from value_investor.research.overlay_refresh import (
        install_gap_fill_tsx_asia_filing_bodies_refresh_hook,
    )

    install_gap_fill_tsx_asia_filing_bodies_refresh_hook()
    mock_tsx.return_value = {  # type: ignore[attr-defined]
        "fetched": 2,
        "with_body_after": 5,
        "note": "refetch_tsx_exchange_filing_bodies",
        "ticker": "MRU.TO",
    }
    mock_yahoo.return_value = {"updated": True, "ticker": "MRU.TO"}  # type: ignore[attr-defined]

    stubs = _stub_gap_fill_refetches()
    for stub in stubs:
        stub.start()
    try:
        pack = gap_fill_sources.prepare_gap_fill_source_pack(
            ticker="MRU.TO",
            company_name="Metro Inc",
            sources_dir=tmp_path,
            open_questions=["annual report filing bodies"],
            market="tsx60",
        )
    finally:
        for stub in reversed(stubs):
            stub.stop()

    mock_tsx.assert_called_once()  # type: ignore[attr-defined]
    assert pack["tsx_exchange_body_refresh"]["fetched"] == 2
    assert pack["body_refetch"]["fetched"] == 2


@patch("value_investor.research.filings.refresh_sources_yahoo_cashflow_metrics")
@patch("value_investor.research.overlay_refresh._refetch_asia_exchange_filing_bodies")
def test_gap_fill_asia_prepare_retries_exchange_bodies_when_prepare_thin(
    mock_asia: object,
    mock_yahoo: object,
    tmp_path: Path,
) -> None:
    """eng-20261229-06 / afa8f40f7e8d96df: hang_seng gap-fill must deepen filing bodies."""
    from value_investor.research.overlay_refresh import (
        install_gap_fill_tsx_asia_filing_bodies_refresh_hook,
    )

    install_gap_fill_tsx_asia_filing_bodies_refresh_hook()
    mock_asia.return_value = {  # type: ignore[attr-defined]
        "fetched": 2,
        "with_body_after": 5,
        "note": "refetch_asia_exchange_filing_bodies",
        "ticker": "1109.HK",
    }
    mock_yahoo.return_value = {"updated": True, "ticker": "1109.HK"}  # type: ignore[attr-defined]

    stubs = _stub_gap_fill_refetches()
    patches = stubs + (
        patch(
            "value_investor.research.filings.ensure_hkex_direct_filings_ingested",
            return_value={"fetched": 0, "with_body_after": 0},
        ),
    )
    for stub in patches:
        stub.start()
    try:
        pack = gap_fill_sources.prepare_gap_fill_source_pack(
            ticker="1109.HK",
            company_name="China Resources Land",
            sources_dir=tmp_path,
            open_questions=["annual report filing bodies"],
            market="hang_seng",
        )
    finally:
        for stub in reversed(patches):
            stub.stop()

    mock_asia.assert_called_once()  # type: ignore[attr-defined]
    assert pack["asia_exchange_body_refresh"]["fetched"] == 2
    assert pack["body_refetch"]["fetched"] == 2


@patch("value_investor.research.filings.refetch_missing_filing_bodies", return_value={"fetched": 0})
@patch(
    "value_investor.research.filings.refetch_residual_filing_bodies", return_value={"fetched": 0}
)
@patch("value_investor.research.filings.reconcile_filings_index_body_flags", return_value={})
@patch("value_investor.research.filings.ingest_filings", return_value={})
@patch("value_investor.research.filings.ensure_hkex_direct_filings_ingested")
def test_refetch_asia_exchange_ladder_calls_hkex_ensure_eng_20270101_07(
    mock_hkex: object,
    _mock_ingest: object,
    _mock_reconcile: object,
    _mock_residual: object,
    _mock_missing: object,
    tmp_path: Path,
) -> None:
    """eng-20270101-07 / afa8f40f7e8d96df: Asia exchange ladder must re-ensure HKEX direct bodies."""
    from value_investor.research.overlay_refresh import _refetch_asia_exchange_filing_bodies

    mock_hkex.return_value = {  # type: ignore[attr-defined]
        "fetched": 3,
        "with_body_before": 0,
        "with_body_after": 3,
        "note": "ensure_hkex_direct_filings_ingested",
    }
    filings_dir = tmp_path / "filings"
    filings_dir.mkdir()
    result = _refetch_asia_exchange_filing_bodies(
        filings_dir,
        ticker="1093.HK",
        company_name="CSPC Pharmaceutical Group",
        sources_dir=tmp_path,
        market="hang_seng",
    )
    mock_hkex.assert_called_once()  # type: ignore[attr-defined]
    assert result["hkex_ensure"]["fetched"] == 3
    assert result["fetched"] == 3
    assert result["note"] == "refetch_asia_exchange_filing_bodies"


def test_gap_fill_retry_exchange_after_hkex_prepare_partial_eng_20270101_07() -> None:
    """eng-20270101-07: partial HKEX ensure on prepare must not skip Asia exchange ladder."""
    from value_investor.research.overlay_refresh import (
        _gap_fill_retry_exchange_filing_bodies_refresh,
    )

    thin_hk = {
        "ch_refetch": {},
        "body_refetch": {
            "fetched": 2,
            "note": "ensure_hkex_direct_filings_ingested",
            "ticker": "1093.HK",
        },
    }
    assert _gap_fill_retry_exchange_filing_bodies_refresh(
        thin_hk,
        ladder_note="refetch_asia_exchange_filing_bodies",
        refresh_key="asia_exchange_body_refresh",
    )


@patch("value_investor.research.filings.refresh_sources_yahoo_cashflow_metrics")
@patch("value_investor.research.overlay_refresh._refetch_asx_exchange_filing_bodies")
def test_gap_fill_asx_hook_rewraps_prepare_after_reload_eng_20270101_07(
    mock_asx: object,
    mock_yahoo: object,
    tmp_path: Path,
) -> None:
    """eng-20270101-07: ASX hook must re-wrap prepare when gap_fill_sources is reloaded."""
    from value_investor.research.overlay_refresh import (
        install_gap_fill_asx_filing_bodies_refresh_hook,
    )

    install_gap_fill_asx_filing_bodies_refresh_hook._installed = True  # type: ignore[attr-defined]
    importlib.reload(gap_fill_sources)
    install_gap_fill_asx_filing_bodies_refresh_hook()

    mock_asx.return_value = {  # type: ignore[attr-defined]
        "fetched": 1,
        "with_body_after": 4,
        "note": "refetch_asx_exchange_filing_bodies",
        "ticker": "IMD.AX",
    }
    mock_yahoo.return_value = {"updated": True, "ticker": "IMD.AX"}  # type: ignore[attr-defined]

    stubs = _stub_gap_fill_refetches()
    for stub in stubs:
        stub.start()
    try:
        pack = gap_fill_sources.prepare_gap_fill_source_pack(
            ticker="IMD.AX",
            company_name="Imdex Limited",
            sources_dir=tmp_path,
            open_questions=["annual report filing bodies"],
            market="asx200",
        )
    finally:
        for stub in reversed(stubs):
            stub.stop()

    mock_asx.assert_called_once()  # type: ignore[attr-defined]
    assert pack["asx_exchange_body_refresh"]["fetched"] == 1


@patch("value_investor.research.filings.refresh_sources_yahoo_cashflow_metrics")
@patch("value_investor.research.overlay_refresh._refetch_us_exchange_filing_bodies")
def test_gap_fill_us_prepare_retries_edgar_bodies_when_prepare_thin(
    mock_us: object,
    mock_yahoo: object,
    tmp_path: Path,
) -> None:
    """eng-20261222-08 / fbde8d7756d7d265: sp500 gap-fill hooks deepen EDGAR bodies."""
    from value_investor.research import gap_fill_sources
    from value_investor.research.overlay_refresh import (
        install_gap_fill_us_filing_bodies_refresh_hook,
    )

    install_gap_fill_us_filing_bodies_refresh_hook()
    mock_us.return_value = {  # type: ignore[attr-defined]
        "fetched": 3,
        "with_body_after": 18,
        "note": "refetch_us_exchange_filing_bodies",
        "ticker": "FIS",
    }
    mock_yahoo.return_value = {"updated": True, "ticker": "FIS"}  # type: ignore[attr-defined]

    stubs = _stub_gap_fill_refetches()
    for stub in stubs:
        stub.start()
    try:
        pack = gap_fill_sources.prepare_gap_fill_source_pack(
            ticker="FIS",
            company_name="Fidelity National Information Services",
            sources_dir=tmp_path,
            open_questions=["SEC 10-K bodies for memo comparison manifest"],
            market="sp500",
        )
    finally:
        for stub in reversed(stubs):
            stub.stop()

    mock_us.assert_called_once()  # type: ignore[attr-defined]
    assert pack["us_exchange_body_refresh"]["fetched"] == 3
    assert pack["body_refetch"]["fetched"] == 3

    saved = json.loads((tmp_path / "gap_fill_source_map.json").read_text(encoding="utf-8"))
    assert saved["us_exchange_body_refresh"]["with_body_after"] == 18
    assert "us_exchange_body_refresh" in saved.get("instructions", "")


@patch("value_investor.research.gap_fill_sources.refetch_missing_filing_bodies")
@patch("value_investor.research.filings.refresh_sources_yahoo_cashflow_metrics")
@patch("value_investor.research.overlay_refresh._refetch_us_exchange_filing_bodies")
def test_gap_fill_us_prepare_retries_edgar_after_partial_missing_fetch(
    mock_us: object,
    mock_yahoo: object,
    mock_missing: object,
    tmp_path: Path,
) -> None:
    """eng-20261222-07 / a53db6458ccfa100: memo comparison manifest US names need EDGAR ladder."""
    from value_investor.research import gap_fill_sources
    from value_investor.research.overlay_refresh import (
        install_gap_fill_us_filing_bodies_refresh_hook,
    )

    install_gap_fill_us_filing_bodies_refresh_hook()
    mock_missing.return_value = {  # type: ignore[attr-defined]
        "fetched": 4,
        "with_body_after": 12,
    }
    mock_us.return_value = {  # type: ignore[attr-defined]
        "fetched": 2,
        "with_body_after": 20,
        "note": "refetch_us_exchange_filing_bodies",
        "ticker": "STX",
    }
    mock_yahoo.return_value = {"updated": True, "ticker": "STX"}  # type: ignore[attr-defined]

    stubs = tuple(
        stub
        for stub in _stub_gap_fill_refetches()
        if stub.attribute != "refetch_missing_filing_bodies"  # type: ignore[attr-defined]
    )
    for stub in stubs:
        stub.start()
    try:
        pack = gap_fill_sources.prepare_gap_fill_source_pack(
            ticker="STX",
            company_name="Seagate Technology",
            sources_dir=tmp_path,
            open_questions=["SEC 10-K bodies for memo comparison manifest"],
            market="nasdaq100",
        )
    finally:
        for stub in reversed(stubs):
            stub.stop()

    mock_us.assert_called_once()  # type: ignore[attr-defined]
    assert pack["us_exchange_body_refresh"]["fetched"] == 2
    assert pack["body_refetch"]["fetched"] == 2


def test_gap_fill_retry_ir_allowlist_body_refresh_after_regional_ladder() -> None:
    """eng-20261227-04 / 5bc8b3ea9d39a874: UK primary must not block IR allowlist retry."""
    from value_investor.research.overlay_refresh import _gap_fill_retry_ir_allowlist_body_refresh

    assert _gap_fill_retry_ir_allowlist_body_refresh(
        {
            "body_refetch": {
                "fetched": 2,
                "note": "refetch_uk_primary_filing_bodies",
            },
            "ir_refetch": {"fetched": 0, "allowlist_count": 3},
        }
    )
    assert not _gap_fill_retry_ir_allowlist_body_refresh(
        {
            "body_refetch": {
                "fetched": 2,
                "note": "refetch_ir_allowlist_filing_bodies",
            },
            "ir_refetch": {"fetched": 2, "allowlist_count": 2},
        }
    )


def test_gap_fill_retry_ir_allowlist_when_partial_unreachable_urls() -> None:
    """eng-20261228-05 / b84f1eda168f0c16: partial IR pass must still schedule gap-closure retry."""
    from value_investor.research.overlay_refresh import _gap_fill_retry_ir_allowlist_body_refresh

    partial = {
        "body_refetch": {
            "fetched": 1,
            "note": "refetch_ir_allowlist_filing_bodies",
            "allowlist_count": 5,
        },
        "ir_refetch": {"fetched": 1, "allowlist_count": 5},
    }
    assert _gap_fill_retry_ir_allowlist_body_refresh(partial)
    complete = {
        "body_refetch": {
            "fetched": 5,
            "note": "refetch_ir_allowlist_filing_bodies",
        },
        "ir_refetch": {"fetched": 5, "allowlist_count": 5},
    }
    assert not _gap_fill_retry_ir_allowlist_body_refresh(complete)


@patch("value_investor.research.filings.reconcile_filings_index_body_flags")
@patch("value_investor.research.filings.refetch_ir_allowlist_filing_bodies")
def test_gap_fill_prepare_retries_ir_allowlist_after_partial_first_pass(
    mock_ir_filings: object,
    mock_reconcile: object,
    tmp_path: Path,
) -> None:
    """eng-20261228-05: gap-closure re-fetches when prepare left unreachable hunter URLs."""
    from value_investor.research.overlay_refresh import (
        install_gap_fill_ir_allowlist_filing_bodies_refresh_hook,
    )

    install_gap_fill_ir_allowlist_filing_bodies_refresh_hook._installed = False  # type: ignore[attr-defined]
    importlib.reload(gap_fill_sources)
    install_gap_fill_ir_allowlist_filing_bodies_refresh_hook()

    mock_reconcile.return_value = {"reconciled": 1}  # type: ignore[attr-defined]
    mock_ir_filings.return_value = {  # type: ignore[attr-defined]
        "fetched": 2,
        "with_body_after": 3,
        "note": "refetch_ir_allowlist_filing_bodies",
    }

    patches = _stub_gap_fill_refetches() + (
        patch(
            "value_investor.research.gap_fill_sources.fetch_filings_ir_allowlist",
            return_value=[{"url": f"https://example.com/ir/{i}.pdf"} for i in range(4)],
        ),
        patch(
            "value_investor.research.gap_fill_sources.refetch_ir_allowlist_filing_bodies",
            return_value={
                "fetched": 1,
                "note": "refetch_ir_allowlist_filing_bodies",
                "allowlist_count": 4,
            },
        ),
    )
    for stub in patches:
        stub.start()
    try:
        pack = gap_fill_sources.prepare_gap_fill_source_pack(
            ticker="ITV.L",
            company_name="ITV plc",
            sources_dir=tmp_path,
            open_questions=["IR allowlist statutory PDFs"],
            market="ftse350",
        )
    finally:
        for stub in reversed(patches):
            stub.stop()

    mock_ir_filings.assert_called_once()  # type: ignore[attr-defined]
    assert pack["ir_refetch"]["fetched"] == 2
    assert pack["ir_refetch"]["allowlist_count"] == 4
    assert pack["ir_allowlist_body_refresh"]["mandatory"] is True


@patch("value_investor.research.filings.reconcile_filings_index_body_flags")
@patch("value_investor.research.filings.refetch_ir_allowlist_filing_bodies")
@patch("value_investor.research.filings.refetch_uk_primary_filing_bodies")
@patch("value_investor.research.filings.refresh_sources_yahoo_cashflow_metrics")
def test_gap_fill_ftse_prepare_retries_ir_allowlist_after_uk_primary(
    mock_yahoo: object,
    mock_uk_filings: object,
    mock_ir_filings: object,
    mock_reconcile: object,
    tmp_path: Path,
) -> None:
    """eng-20261227-04: gap-closure re-fetches hunter IR URLs after UK overwrote body_refetch."""
    from value_investor.research import gap_fill_sources
    from value_investor.research.overlay_refresh import (
        install_gap_fill_ir_allowlist_filing_bodies_refresh_hook,
        install_gap_fill_uk_filing_bodies_refresh_hook,
    )

    install_gap_fill_uk_filing_bodies_refresh_hook._installed = False  # type: ignore[attr-defined]
    install_gap_fill_ir_allowlist_filing_bodies_refresh_hook._installed = False  # type: ignore[attr-defined]
    importlib.reload(gap_fill_sources)
    install_gap_fill_uk_filing_bodies_refresh_hook()
    install_gap_fill_ir_allowlist_filing_bodies_refresh_hook()

    mock_yahoo.return_value = {"updated": True, "ticker": "FGP.L"}  # type: ignore[attr-defined]
    mock_reconcile.return_value = {"reconciled": 1}  # type: ignore[attr-defined]
    mock_uk_filings.return_value = {  # type: ignore[attr-defined]
        "fetched": 2,
        "with_body_after": 4,
        "note": "refetch_uk_primary_filing_bodies",
    }
    mock_ir_filings.return_value = {  # type: ignore[attr-defined]
        "fetched": 2,
        "with_body_after": 5,
        "note": "refetch_ir_allowlist_filing_bodies",
    }

    patches = _stub_gap_fill_refetches() + (
        patch(
            "value_investor.research.gap_fill_sources.fetch_filings_ir_allowlist",
            return_value=[
                {"url": "https://www.firstgroupplc.com/investors/results/2025.pdf"},
                {"url": "https://www.firstgroupplc.com/investors/results/2024.pdf"},
            ],
        ),
        patch(
            "value_investor.research.gap_fill_sources.refetch_ir_allowlist_filing_bodies",
            return_value={
                "fetched": 0,
                "note": "refetch_ir_allowlist_filing_bodies",
                "allowlist_count": 2,
            },
        ),
        patch(
            "value_investor.research.gap_fill_sources.refetch_uk_primary_filing_bodies",
            return_value={
                "fetched": 1,
                "note": "refetch_ir_allowlist_filing_bodies",
                "companies_house": {},
            },
        ),
    )
    for stub in patches:
        stub.start()
    try:
        pack = gap_fill_sources.prepare_gap_fill_source_pack(
            ticker="FGP.L",
            company_name="FirstGroup plc",
            sources_dir=tmp_path,
            open_questions=["IR allowlist statutory PDFs"],
            market="ftse350",
        )
    finally:
        for stub in reversed(patches):
            stub.stop()

    mock_ir_filings.assert_called_once()  # type: ignore[attr-defined]
    assert pack["ir_allowlist_body_refresh"]["fetched"] == 2
    assert pack["body_refetch"]["note"] == "refetch_ir_allowlist_filing_bodies"
    assert pack["body_refetch"]["fetched"] == 2


def test_refresh_dashboard_bundle_installs_gap_fill_hooks(tmp_path: Path) -> None:
    """eng-20261220-08: ingest-improvement overlay path must wire gap-fill hooks in-process."""
    from value_investor.research.overlay_refresh import (
        install_gap_fill_peer_manifest_scope_guard,
        refresh_dashboard_bundle,
    )

    bundle_path = tmp_path / "latest.json"
    write_json(
        bundle_path,
        {
            "reports": [
                {
                    "ticker": "AAA.L",
                    "name": "Alpha",
                    "signal": "buy",
                    "models_passed": 8,
                    "model_count": 20,
                    "composite_score": 0.7,
                    "sector_composite_score": 0.6,
                    "families_passed": 3,
                    "data_quality_score": 0.8,
                    "metrics_present": 16,
                    "metrics_total": 20,
                    "weeks_at_signal": 1,
                    "signal_trend": "new",
                    "conviction_score": 0.6,
                    "stability_label": "new",
                    "timing_signal": "neutral",
                    "timing_score": 0.0,
                    "action_note": "",
                    "summary": "",
                    "passed_models": [],
                    "key_metrics": {},
                }
            ],
            "research": [
                {"ticker": "AAA.L", "name": "Alpha", "research_verdict": "accumulate"},
            ],
        },
        compact=True,
    )
    refresh_dashboard_bundle(bundle_path, output_dir=tmp_path / "output")
    assert getattr(install_gap_fill_peer_manifest_scope_guard, "_installed", False) is True


def test_repo_root_from_dashboard_bundle_finds_registration(tmp_path: Path) -> None:
    from value_investor.research.overlay_refresh import _repo_root_from_dashboard_bundle

    (tmp_path / "docs" / "data").mkdir(parents=True)
    (tmp_path / "docs" / "data" / "strategy_book_registration.json").write_text(
        "{}", encoding="utf-8"
    )
    bundle = tmp_path / "docs" / "data" / "latest.json"
    bundle.write_text("{}", encoding="utf-8")
    assert _repo_root_from_dashboard_bundle(bundle) == tmp_path


def test_repo_root_from_dashboard_bundle_returns_none_for_isolated_dir(tmp_path: Path) -> None:
    from value_investor.research.overlay_refresh import _repo_root_from_dashboard_bundle

    bundle = tmp_path / "latest.json"
    bundle.write_text("{}", encoding="utf-8")
    assert _repo_root_from_dashboard_bundle(bundle) is None


@patch("value_investor.strategy_book_regime_wait_shadow.run_regime_wait_shadow")
def test_maybe_refresh_strategy_book_regime_wait_shadow_when_missing(
    mock_run: object,
    tmp_path: Path,
) -> None:
    """eng-20261221-06 / acfd1b53a24c7d44: backfill missing regime-wait shadow store."""
    from value_investor.research.overlay_refresh import (
        maybe_refresh_strategy_book_regime_wait_shadow,
    )

    (tmp_path / "docs" / "data").mkdir(parents=True)
    (tmp_path / "docs" / "data" / "strategy_book_registration.json").write_text(
        "{}", encoding="utf-8"
    )
    mock_run.return_value = {  # type: ignore[attr-defined]
        "wrote": True,
        "dry_run": False,
        "episodes": 3,
        "errors": 0,
    }
    slot = datetime(2026, 12, 21, 21, 30, tzinfo=UTC)
    out = maybe_refresh_strategy_book_regime_wait_shadow(repo_root=tmp_path, now=slot)
    assert out["refreshed"] is True
    mock_run.assert_called_once()  # type: ignore[attr-defined]
    assert mock_run.call_args.kwargs["apply"] is True  # type: ignore[attr-defined]


@patch("value_investor.strategy_book_regime_wait_shadow.run_regime_wait_shadow")
def test_maybe_refresh_strategy_book_regime_wait_shadow_skips_when_fresh(
    mock_run: object,
    tmp_path: Path,
) -> None:
    from value_investor.research.overlay_refresh import (
        maybe_refresh_strategy_book_regime_wait_shadow,
    )
    from value_investor.strategy_book_signals import repo_paths

    paths = repo_paths(tmp_path)
    paths.data.mkdir(parents=True, exist_ok=True)
    paths.registration.write_text("{}", encoding="utf-8")
    slot = datetime(2026, 12, 21, 21, 30, tzinfo=UTC)
    write_json(
        paths.data / "strategy_book_regime_wait_shadow.json",
        {"generated_at": slot.isoformat(), "episodes": [], "boards": {}},
        compact=True,
    )
    out = maybe_refresh_strategy_book_regime_wait_shadow(repo_root=tmp_path, now=slot)
    assert out.get("skipped") is True
    mock_run.assert_not_called()  # type: ignore[attr-defined]


@patch("value_investor.strategy_book_slot_ranking_bench.refresh_store")
def test_maybe_refresh_strategy_book_slot_ranking_bench_when_missing(
    mock_refresh: object,
    tmp_path: Path,
) -> None:
    """eng-20261228-03 / 2b91556412762f79: backfill missing slot-ranking bench store."""
    from value_investor.research.overlay_refresh import (
        maybe_refresh_strategy_book_slot_ranking_bench,
    )

    (tmp_path / "docs" / "data").mkdir(parents=True)
    (tmp_path / "docs" / "data" / "strategy_book_registration.json").write_text(
        "{}", encoding="utf-8"
    )
    mock_refresh.return_value = {  # type: ignore[attr-defined]
        "ok": True,
        "wrote": True,
        "kept_entries": 10,
        "primary_entries": 12,
    }
    slot = datetime(2026, 12, 28, 21, 30, tzinfo=UTC)
    out = maybe_refresh_strategy_book_slot_ranking_bench(repo_root=tmp_path, now=slot)
    assert out["refreshed"] is True
    mock_refresh.assert_called_once()  # type: ignore[attr-defined]
    assert mock_refresh.call_args.kwargs["apply"] is True  # type: ignore[attr-defined]


@patch("value_investor.strategy_book_slot_ranking_bench.refresh_store")
def test_maybe_refresh_strategy_book_slot_ranking_bench_skips_when_fresh(
    mock_refresh: object,
    tmp_path: Path,
) -> None:
    from value_investor.research.overlay_refresh import (
        maybe_refresh_strategy_book_slot_ranking_bench,
    )
    from value_investor.strategy_book_signals import repo_paths

    paths = repo_paths(tmp_path)
    paths.data.mkdir(parents=True, exist_ok=True)
    paths.registration.write_text("{}", encoding="utf-8")
    slot = datetime(2026, 12, 28, 21, 30, tzinfo=UTC)
    write_json(
        paths.data / "strategy_book_slot_ranking_bench.json",
        {
            "generated_at": slot.isoformat(),
            "kept_entries": 10,
            "primary_entries": 12,
            "bench_promotion": {},
        },
        compact=True,
    )
    out = maybe_refresh_strategy_book_slot_ranking_bench(repo_root=tmp_path, now=slot)
    assert out.get("skipped") is True
    mock_refresh.assert_not_called()  # type: ignore[attr-defined]


@patch("value_investor.strategy_book_slot_ranking_bench.refresh_store")
def test_maybe_refresh_strategy_book_slot_ranking_bench_when_stale(
    mock_refresh: object,
    tmp_path: Path,
) -> None:
    """eng-20261230-01 / f9f4e6d1d9416aa7: backfill stale slot-ranking bench store."""
    from value_investor.research.overlay_refresh import (
        maybe_refresh_strategy_book_slot_ranking_bench,
    )
    from value_investor.strategy_book_signals import repo_paths

    paths = repo_paths(tmp_path)
    paths.data.mkdir(parents=True, exist_ok=True)
    paths.registration.write_text("{}", encoding="utf-8")
    slot = datetime(2026, 12, 29, 21, 30, tzinfo=UTC)
    stale_morning = datetime(2026, 12, 29, 8, 31, 45, tzinfo=UTC)
    write_json(
        paths.data / "strategy_book_slot_ranking_bench.json",
        {
            "generated_at": stale_morning.isoformat(),
            "kept_entries": 10,
            "primary_entries": 12,
            "bench_promotion": {},
        },
        compact=True,
    )
    mock_refresh.return_value = {  # type: ignore[attr-defined]
        "ok": True,
        "wrote": True,
        "kept_entries": 10,
        "primary_entries": 12,
    }
    now = datetime(2026, 12, 30, 2, 0, tzinfo=UTC)
    out = maybe_refresh_strategy_book_slot_ranking_bench(repo_root=tmp_path, now=now)
    assert out["refreshed"] is True
    mock_refresh.assert_called_once()  # type: ignore[attr-defined]
    assert mock_refresh.call_args.kwargs["apply"] is True  # type: ignore[attr-defined]
    stamped = mock_refresh.call_args.kwargs["generated_at"]  # type: ignore[attr-defined]
    assert stamped >= slot


@patch(
    "value_investor.research.overlay_refresh.maybe_refresh_strategy_book_slot_ranking_bench",
    return_value={"refreshed": True},
)
def test_refresh_dashboard_bundle_refreshes_slot_ranking_bench_without_documents(
    mock_bench: object,
    tmp_path: Path,
) -> None:
    """eng-20261230-01: gap-closure entry must backfill bench even when overlay docs are absent."""
    from value_investor.research.overlay_refresh import refresh_dashboard_bundle

    data_dir = tmp_path / "docs" / "data"
    data_dir.mkdir(parents=True)
    (data_dir / "strategy_book_registration.json").write_text("{}", encoding="utf-8")
    bundle_path = data_dir / "latest.json"
    write_json(
        bundle_path,
        {"reports": [{"ticker": "AAA.L", "signal": "buy"}]},
        compact=True,
    )
    assert refresh_dashboard_bundle(bundle_path, output_dir=tmp_path / "output") == 0
    mock_bench.assert_called_once()  # type: ignore[attr-defined]


@patch("value_investor.research.overlay_refresh._maybe_refresh_strategy_book_instruments")
def test_ingest_publish_hook_refreshes_when_overlay_skips_bundle(
    mock_instruments: object,
    tmp_path: Path,
) -> None:
    """eng-20270102-04 / f9f4e6d1d9416aa7: stale publish import still backfills bench store."""
    import value_investor.research.ingest as ingest_mod
    import value_investor.research.overlay_refresh as overlay_refresh_mod

    importlib.reload(ingest_mod)
    stale_publish = ingest_mod.reconcile_committed_research_publish
    assert not getattr(stale_publish, "_strategy_book_instrument_refresh_hook", False)

    data_dir = tmp_path / "docs" / "data"
    data_dir.mkdir(parents=True)
    (data_dir / "strategy_book_registration.json").write_text("{}", encoding="utf-8")
    write_json(
        data_dir / "latest.json",
        {"reports": [{"ticker": "AAA.L", "signal": "buy", "research_verdict": "buy"}]},
        compact=True,
    )
    cohesion = {
        "committed_not_wired_in_universe": [],
        "report_verdict_drift_in_universe": [],
    }
    with (
        patch.object(ingest_mod, "research_overlay_cohesion_metrics", return_value=cohesion),
        patch.object(ingest_mod, "reconcile_committed_research_index", return_value={}),
        patch.object(ingest_mod, "reconcile_committed_overlay_index", return_value={}),
        patch(
            "value_investor.scoring.snapshot.sync_committed_research_verdict_snapshots",
            return_value=0,
        ),
    ):
        stale_publish(
            data_dir=data_dir,
            dest_dir=tmp_path / "docs",
            output_dir=tmp_path / "output",
        )

    mock_instruments.assert_called_once()  # type: ignore[attr-defined]


@patch("value_investor.strategy_book_memo_job.run_pending_fill_memo_pass")
def test_maybe_refresh_strategy_book_pending_fill_memo_pass_when_missing(
    mock_run: object,
    tmp_path: Path,
) -> None:
    """eng-20261229-04 / a176f8190a2ac0e0: backfill missing pending_fill_memo_pass on forward status."""
    from value_investor.research.overlay_refresh import (
        maybe_refresh_strategy_book_pending_fill_memo_pass,
    )
    from value_investor.strategy_book_rules import FORWARD_STATUS_NAME, forward_live
    from value_investor.strategy_book_signals import repo_paths

    paths = repo_paths(tmp_path)
    paths.data.mkdir(parents=True, exist_ok=True)
    paths.registration.write_text(
        json.dumps(
            {
                "registration_id": "owner-strategy-book-v0",
                "signed_at": "2026-01-01T00:00:00+00:00",
                "forward_live": True,
            }
        ),
        encoding="utf-8",
    )
    slot = datetime(2026, 12, 29, 21, 30, tzinfo=UTC)
    write_json(
        paths.data / FORWARD_STATUS_NAME,
        {
            "generated_at": slot.isoformat(),
            "forward_live": True,
            "pending_fill": 2,
        },
        compact=True,
    )
    mock_run.return_value = {  # type: ignore[attr-defined]
        "spend_enabled": True,
        "pending_fill_candidates": 2,
        "requested": 1,
        "attempted": 1,
        "observe_only": True,
    }
    assert forward_live(paths.registration)
    out = maybe_refresh_strategy_book_pending_fill_memo_pass(repo_root=tmp_path, now=slot)
    assert out["refreshed"] is True
    mock_run.assert_called_once()  # type: ignore[attr-defined]
    stored = read_json(paths.data / FORWARD_STATUS_NAME)
    assert isinstance(stored.get("pending_fill_memo_pass"), dict)
    assert stored["pending_fill_memo_pass"]["requested"] == 1


@patch("value_investor.strategy_book_memo_job.run_pending_fill_memo_pass")
def test_maybe_refresh_strategy_book_pending_fill_memo_pass_skips_when_present(
    mock_run: object,
    tmp_path: Path,
) -> None:
    from value_investor.research.overlay_refresh import (
        maybe_refresh_strategy_book_pending_fill_memo_pass,
    )
    from value_investor.strategy_book_rules import FORWARD_STATUS_NAME
    from value_investor.strategy_book_signals import repo_paths

    paths = repo_paths(tmp_path)
    paths.data.mkdir(parents=True, exist_ok=True)
    paths.registration.write_text("{}", encoding="utf-8")
    slot = datetime(2026, 12, 29, 21, 30, tzinfo=UTC)
    write_json(
        paths.data / FORWARD_STATUS_NAME,
        {
            "generated_at": slot.isoformat(),
            "pending_fill_memo_pass": {"pending_fill_candidates": 0, "requested": 0},
        },
        compact=True,
    )
    out = maybe_refresh_strategy_book_pending_fill_memo_pass(repo_root=tmp_path, now=slot)
    assert out.get("skipped") is True
    mock_run.assert_not_called()  # type: ignore[attr-defined]


def test_gap_fill_library_cold_hydrate_materializes_cold_only_bodies(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """eng-20261223-06 / 3640c156c660adda: gap-fill copies S3-only library bodies locally."""
    import hashlib

    from value_investor.library_remote import (
        LIBRARY_DATA_MODE_HYBRID,
        InMemoryColdFetcher,
        LibraryStore,
        reset_library_store_for_tests,
    )
    from value_investor.library_remote_manifest import LibraryRemoteManifest, LibraryRemoteObject
    from value_investor.research.overlay_refresh import (
        _gap_fill_hydrate_library_cold_filing_bodies,
    )

    reset_library_store_for_tests()
    library_root = tmp_path / "docs" / "data" / "library"
    ticker = "COLD.US"
    market = "sp500"
    row_id = "abc123deadbeef"
    rel = f"markets/{market}/screen/research/{ticker}/sources/filings/bodies/{row_id}.txt"
    lib_path = library_root / rel
    lib_path.parent.mkdir(parents=True)
    payload = (
        b"COLD STORE CORP annual report and financial statements for the fiscal year. "
        b"Revenue increased and operating income reflects statutory disclosure under "
        b"exchange rules. Management discussion of results and liquidity appears below. "
        b"Consolidated balance sheet and cash flow from operations are included herein. "
    )
    bucket_prefix = "s3://test-bucket/ftse-library-cold/"
    digest = hashlib.sha256(payload).hexdigest()
    manifest = LibraryRemoteManifest(
        bucket_prefix=bucket_prefix,
        generation_id="gen-test",
        created_at="2026-12-23T00:00:00Z",
        objects=[
            LibraryRemoteObject(
                rel_path=rel,
                sha256=digest,
                bytes=len(payload),
                s3_key=f"objects/sha256/{digest[:2]}/{digest}",
                content_addressed=True,
            )
        ],
        residency=[],
    )
    fetcher = InMemoryColdFetcher()
    fetcher.put(manifest.objects[0].s3_key, payload, bucket_prefix=bucket_prefix)
    import value_investor.library_remote.store as store_mod

    store_mod._store_singleton = LibraryStore(
        library_root=library_root,
        mode=LIBRARY_DATA_MODE_HYBRID,
        manifest=manifest,
        fetcher=fetcher,
    )
    monkeypatch.chdir(tmp_path)

    lib_sources = library_root / "markets" / market / "screen" / "research" / ticker / "sources"
    lib_index = lib_sources / "filings" / "filings_index.json"
    lib_index.parent.mkdir(parents=True, exist_ok=True)
    lib_index.write_text(
        json.dumps(
            {
                "filings": [
                    {
                        "id": row_id,
                        "has_body": True,
                        "headline": "10-K",
                        "url": "https://example.test/filing",
                    }
                ],
                "summary": {"with_body": 1},
            }
        ),
        encoding="utf-8",
    )
    assert not lib_path.is_file()

    gap_sources = tmp_path / "gap_pack" / "sources"
    gap_filings = gap_sources / "filings"
    gap_filings.mkdir(parents=True)
    write_json(
        gap_filings / "filings_index.json",
        {
            "filings": [
                {
                    "id": row_id,
                    "has_body": False,
                    "headline": "10-K",
                    "url": "https://example.test/filing",
                }
            ],
            "summary": {"with_body": 0},
        },
        compact=True,
    )

    out = _gap_fill_hydrate_library_cold_filing_bodies(
        sources_dir=gap_sources,
        ticker=ticker,
        company_name="Cold Store Corp",
        market=market,
    )
    assert out.get("skipped") is False
    assert out["materialized"] == 1
    local_body = gap_filings / "bodies" / f"{row_id}.txt"
    assert local_body.is_file()
    assert local_body.read_text(encoding="utf-8") == payload.decode("utf-8")
    index_after = json.loads((gap_filings / "filings_index.json").read_text(encoding="utf-8"))
    assert index_after["summary"]["with_body"] == 1


def _cold_hybrid_fixture(
    tmp_path: Path,
    *,
    rel: str,
    ticker: str,
    row_id: str,
    payload: bytes,
    monkeypatch: pytest.MonkeyPatch,
) -> Path:
    """In-memory hybrid store with one cold-only filing body (no warm disk copy)."""
    import hashlib

    from value_investor.library_remote import (
        LIBRARY_DATA_MODE_HYBRID,
        InMemoryColdFetcher,
        LibraryStore,
        reset_library_store_for_tests,
    )
    from value_investor.library_remote_manifest import LibraryRemoteManifest, LibraryRemoteObject

    reset_library_store_for_tests()
    library_root = tmp_path / "docs" / "data" / "library"
    lib_path = library_root / rel
    lib_path.parent.mkdir(parents=True)
    bucket_prefix = "s3://test-bucket/ftse-library-cold/"
    digest = hashlib.sha256(payload).hexdigest()
    manifest = LibraryRemoteManifest(
        bucket_prefix=bucket_prefix,
        generation_id="gen-test",
        created_at="2026-12-23T00:00:00Z",
        objects=[
            LibraryRemoteObject(
                rel_path=rel,
                sha256=digest,
                bytes=len(payload),
                s3_key=f"objects/sha256/{digest[:2]}/{digest}",
                content_addressed=True,
            )
        ],
        residency=[],
    )
    fetcher = InMemoryColdFetcher()
    fetcher.put(manifest.objects[0].s3_key, payload, bucket_prefix=bucket_prefix)
    import value_investor.library_remote.store as store_mod

    store_mod._store_singleton = LibraryStore(
        library_root=library_root,
        mode=LIBRARY_DATA_MODE_HYBRID,
        manifest=manifest,
        fetcher=fetcher,
    )
    monkeypatch.chdir(tmp_path)
    assert not lib_path.is_file()
    return library_root


def test_gap_fill_library_cold_hydrate_stale_has_body_index(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """eng-20261223-05 / b19065ad: hydrate when index claims has_body but pack has no file."""
    from value_investor.research.overlay_refresh import _gap_fill_hydrate_library_cold_filing_bodies

    ticker = "STALE.US"
    market = "sp500"
    row_id = "deadbeef00000001"
    rel = f"markets/{market}/screen/research/{ticker}/sources/filings/bodies/{row_id}.txt"
    payload = (
        b"Stale has_body flag but warm dual-write missed this statutory filing body text. "
        b"Operating income and revenue commentary for investors appears in this section. "
        b"Consolidated statements and liquidity discussion continue below for the fiscal year."
    )
    library_root = _cold_hybrid_fixture(
        tmp_path,
        rel=rel,
        ticker=ticker,
        row_id=row_id,
        payload=payload,
        monkeypatch=monkeypatch,
    )
    lib_sources = library_root / "markets" / market / "screen" / "research" / ticker / "sources"
    lib_index = lib_sources / "filings" / "filings_index.json"
    lib_index.parent.mkdir(parents=True, exist_ok=True)
    lib_index.write_text(
        json.dumps(
            {
                "filings": [
                    {
                        "id": row_id,
                        "has_body": True,
                        "headline": "10-K",
                        "url": "https://example.test/filing",
                    }
                ],
                "summary": {"with_body": 1},
            }
        ),
        encoding="utf-8",
    )

    gap_sources = tmp_path / "gap_stale" / "sources"
    gap_filings = gap_sources / "filings"
    gap_filings.mkdir(parents=True)
    write_json(
        gap_filings / "filings_index.json",
        {
            "filings": [
                {
                    "id": row_id,
                    "has_body": True,
                    "headline": "10-K",
                    "url": "https://example.test/filing",
                }
            ],
            "summary": {"with_body": 1},
        },
        compact=True,
    )

    out = _gap_fill_hydrate_library_cold_filing_bodies(
        sources_dir=gap_sources,
        ticker=ticker,
        company_name="Stale Body Corp",
        market=market,
    )
    assert out.get("skipped") is False
    assert out["materialized"] == 1
    assert (gap_filings / "bodies" / f"{row_id}.txt").read_text(encoding="utf-8") == payload.decode(
        "utf-8"
    )


def test_gap_fill_library_cold_hydrate_catalogue_handoff_without_market(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """eng-20261223-05 / b19065ad: T212 catalogue gap-fill resolves catalogue_explorer sources."""
    from value_investor.catalogue_universe import catalogue_sources_dir
    from value_investor.research.overlay_refresh import _gap_fill_hydrate_library_cold_filing_bodies

    ticker = "CAT.US"
    row_id = "cafebabecafebabe"
    rel = f"catalogue_explorer/research/{ticker}/sources/filings/bodies/{row_id}.txt"
    payload = (
        b"Catalogue explorer cold-only body after library-cold-dual-write workflow failed. "
        b"Annual report narrative for Trading 212 handoff ingest without an explicit market id. "
        b"Cash flow and balance sheet detail for gap-closure observers appears in this text file."
    )
    _cold_hybrid_fixture(
        tmp_path,
        rel=rel,
        ticker=ticker,
        row_id=row_id,
        payload=payload,
        monkeypatch=monkeypatch,
    )
    lib_sources = catalogue_sources_dir(tmp_path / "docs" / "data" / "library", ticker)
    lib_index = lib_sources / "filings" / "filings_index.json"
    lib_index.parent.mkdir(parents=True, exist_ok=True)
    lib_index.write_text(
        json.dumps(
            {
                "filings": [
                    {
                        "id": row_id,
                        "has_body": False,
                        "headline": "10-K",
                        "url": "https://example.test/filing",
                    }
                ],
                "summary": {"with_body": 0},
            }
        ),
        encoding="utf-8",
    )

    gap_sources = tmp_path / "gap_cat" / "sources"
    gap_filings = gap_sources / "filings"
    gap_filings.mkdir(parents=True)
    write_json(
        gap_filings / "filings_index.json",
        {
            "filings": [
                {
                    "id": row_id,
                    "has_body": False,
                    "headline": "10-K",
                    "url": "https://example.test/filing",
                }
            ],
            "summary": {"with_body": 0},
        },
        compact=True,
    )

    out = _gap_fill_hydrate_library_cold_filing_bodies(
        sources_dir=gap_sources,
        ticker=ticker,
        company_name="Catalogue Handoff Corp",
        market=None,
    )
    assert out.get("skipped") is False
    assert out["materialized"] == 1


def test_gap_fill_library_sources_candidate_dirs_includes_ftse_committed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """eng-20261226-04 / 88469199871c41df: FTSE gap-closure reads docs/data/research sources."""
    from value_investor.research.overlay_refresh import _gap_fill_library_sources_candidate_dirs

    monkeypatch.chdir(tmp_path)
    ticker = "FGP.L"
    ftse_sources = tmp_path / "docs" / "data" / "research" / ticker / "sources"
    ftse_sources.mkdir(parents=True)
    (ftse_sources / "filings").mkdir()

    candidates = _gap_fill_library_sources_candidate_dirs(ticker=ticker, market="ftse350")
    assert [path.resolve() for path in candidates] == [ftse_sources.resolve()]


def test_gap_fill_library_sources_candidate_dirs_uk_ticker_without_market(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """eng-20261226-01 / 88469199871c41df: .L handoffs still resolve committed FTSE sources."""
    from value_investor.research.overlay_refresh import _gap_fill_library_sources_candidate_dirs

    monkeypatch.chdir(tmp_path)
    ticker = "BTRW.L"
    ftse_sources = tmp_path / "docs" / "data" / "research" / ticker / "sources"
    ftse_sources.mkdir(parents=True)

    candidates = _gap_fill_library_sources_candidate_dirs(ticker=ticker, market=None)
    assert ftse_sources.resolve() in [path.resolve() for path in candidates]


def test_gap_fill_library_sources_dir_prefers_sibling_bind_root(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """eng-20261229-03 / 6b6e419465941688: gap-closure hydrates memo-ranking sibling sources."""
    from value_investor.research.overlay_refresh import (
        _gap_fill_hydrate_library_cold_filing_bodies,
        _gap_fill_library_sources_dir,
    )

    monkeypatch.chdir(tmp_path)
    lib = tmp_path / "docs" / "data" / "library"
    status = tmp_path / "docs" / "data" / "market_status.json"
    write_json(
        status,
        {
            "markets": [
                {"market_id": "cac40", "is_graduated": True},
                {"market_id": "euro_stoxx50", "is_graduated": True},
            ]
        },
        compact=True,
    )
    ticker = "TTE.PA"
    stub_sources = lib / "markets" / "cac40" / "screen" / "research" / ticker / "sources"
    stub_filings = stub_sources / "filings"
    stub_filings.mkdir(parents=True)
    write_json(
        stub_filings / "filings_index.json",
        {
            "summary": {
                "total": 1,
                "with_body": 0,
                "period_coverage": {
                    "annual": {"total": 1, "with_body": 0},
                    "interim": {"total": 0, "with_body": 0},
                },
            }
        },
        compact=True,
    )
    peer_sources = lib / "markets" / "euro_stoxx50" / "screen" / "research" / ticker / "sources"
    peer_filings = peer_sources / "filings" / "bodies"
    peer_filings.mkdir(parents=True)
    row_id = "peer-annual"
    (peer_filings / f"{row_id}.txt").write_text(
        "Peer shard annual filing body text for statutory accounts and disclosures.",
        encoding="utf-8",
    )
    write_json(
        peer_sources / "filings" / "filings_index.json",
        {
            "filings": [{"id": row_id, "has_body": True, "headline": "Annual"}],
            "summary": {
                "total": 1,
                "with_body": 1,
                "period_coverage": {
                    "annual": {"total": 1, "with_body": 1},
                    "interim": {"total": 0, "with_body": 0},
                },
            },
        },
        compact=True,
    )

    gap_sources = tmp_path / "gap" / "sources"
    gap_filings = gap_sources / "filings"
    gap_filings.mkdir(parents=True)
    write_json(
        gap_filings / "filings_index.json",
        {
            "filings": [{"id": row_id, "has_body": False, "headline": "Annual"}],
            "summary": {"with_body": 0, "total": 1},
        },
        compact=True,
    )

    picked = _gap_fill_library_sources_dir(gap_sources, ticker=ticker, market="cac40")
    assert picked is not None
    assert picked.resolve() == peer_sources.resolve()

    out = _gap_fill_hydrate_library_cold_filing_bodies(
        sources_dir=gap_sources,
        ticker=ticker,
        company_name="TotalEnergies",
        market="cac40",
    )
    assert out.get("skipped") is False
    assert out["materialized"] == 1
    assert (gap_filings / "bodies" / f"{row_id}.txt").is_file()


def test_gap_fill_library_sources_dir_prefers_sibling_when_market_unset_eng_20270101_05(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """eng-20270101-05 / 6b6e419465941688: catalogue handoffs still hydrate sibling bind roots."""
    from value_investor.research.overlay_refresh import (
        _gap_fill_archive_market_ids,
        _gap_fill_hydrate_library_cold_filing_bodies,
        _gap_fill_library_sources_dir,
    )

    monkeypatch.chdir(tmp_path)
    lib = tmp_path / "docs" / "data" / "library"
    ticker = "TTE.PA"
    row_id = "peer-annual-unset-market"
    stub_sources = lib / "markets" / "cac40" / "screen" / "research" / ticker / "sources"
    stub_filings = stub_sources / "filings"
    stub_filings.mkdir(parents=True)
    (stub_sources.parent / "research.md").write_text("memo stub", encoding="utf-8")
    write_json(
        stub_filings / "filings_index.json",
        {
            "summary": {
                "total": 1,
                "with_body": 0,
                "period_coverage": {
                    "annual": {"total": 1, "with_body": 0},
                    "interim": {"total": 0, "with_body": 0},
                },
            }
        },
        compact=True,
    )
    peer_sources = lib / "markets" / "euro_stoxx50" / "screen" / "research" / ticker / "sources"
    peer_filings = peer_sources / "filings" / "bodies"
    peer_filings.mkdir(parents=True)
    (peer_filings / f"{row_id}.txt").write_text(
        "Peer shard annual filing body for catalogue handoff with unset market.",
        encoding="utf-8",
    )
    write_json(
        peer_sources / "filings" / "filings_index.json",
        {
            "filings": [{"id": row_id, "has_body": True, "headline": "Annual"}],
            "summary": {
                "total": 1,
                "with_body": 1,
                "period_coverage": {
                    "annual": {"total": 1, "with_body": 1},
                    "interim": {"total": 0, "with_body": 0},
                },
            },
        },
        compact=True,
    )

    gap_sources = tmp_path / "gap_unset" / "sources"
    gap_filings = gap_sources / "filings"
    gap_filings.mkdir(parents=True)
    write_json(
        gap_filings / "filings_index.json",
        {
            "filings": [{"id": row_id, "has_body": False, "headline": "Annual"}],
            "summary": {"with_body": 0, "total": 1},
        },
        compact=True,
    )

    picked = _gap_fill_library_sources_dir(gap_sources, ticker=ticker, market=None)
    assert picked is not None
    assert picked.resolve() == peer_sources.resolve()

    archive_ids = _gap_fill_archive_market_ids(market=None, ticker=ticker)
    assert "cac40" in archive_ids
    assert "euro_stoxx50" in archive_ids

    out = _gap_fill_hydrate_library_cold_filing_bodies(
        sources_dir=gap_sources,
        ticker=ticker,
        company_name="TotalEnergies",
        market=None,
    )
    assert out.get("skipped") is False
    assert out["materialized"] == 1
    assert (gap_filings / "bodies" / f"{row_id}.txt").is_file()


def test_gap_fill_library_sources_dir_resolves_warm_bodies_without_index(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """eng-20261226-01: committed FTSE bodies count even when filings_index is only on the gap pack."""
    from value_investor.research.overlay_refresh import _gap_fill_library_sources_dir

    monkeypatch.chdir(tmp_path)
    ticker = "KIE.L"
    committed = tmp_path / "docs" / "data" / "research" / ticker / "sources"
    bodies = committed / "filings" / "bodies"
    bodies.mkdir(parents=True)
    (bodies / "warm_only.txt").write_text("warm committed body", encoding="utf-8")

    gap_sources = tmp_path / "gap_kie" / "sources"
    gap_sources.mkdir(parents=True)

    resolved = _gap_fill_library_sources_dir(gap_sources, ticker=ticker, market="ftse350")
    assert resolved is not None
    assert resolved.resolve() == committed.resolve()


def test_gap_fill_ftse_committed_hydrate_materializes_bodies(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """eng-20261226-04: FTSE ingest-improvement gap-fill copies committed filing bodies."""
    from value_investor.research.overlay_refresh import _gap_fill_hydrate_library_cold_filing_bodies

    monkeypatch.chdir(tmp_path)
    ticker = "IAG.L"
    row_id = "ftse_ingest_gap_fill_body"
    committed = tmp_path / "docs" / "data" / "research" / ticker / "sources"
    bodies = committed / "filings" / "bodies"
    bodies.mkdir(parents=True)
    payload = (
        "International Airlines Group annual report statutory accounts narrative. "
        "Revenue passenger kilometres and operating profit under IFRS disclosure rules. "
    )
    (bodies / f"{row_id}.txt").write_text(payload, encoding="utf-8")
    write_json(
        committed / "filings" / "filings_index.json",
        {
            "filings": [{"id": row_id, "has_body": True, "headline": "Annual report"}],
            "summary": {"with_body": 1},
        },
        compact=True,
    )

    gap_sources = tmp_path / "gap_ftse" / "sources"
    gap_filings = gap_sources / "filings"
    gap_filings.mkdir(parents=True)
    write_json(
        gap_filings / "filings_index.json",
        {
            "filings": [{"id": row_id, "has_body": False, "headline": "Annual report"}],
            "summary": {"with_body": 0},
        },
        compact=True,
    )

    out = _gap_fill_hydrate_library_cold_filing_bodies(
        sources_dir=gap_sources,
        ticker=ticker,
        company_name="IAG",
        market="ftse350",
    )
    assert out.get("skipped") is False
    assert out["materialized"] == 1
    assert (gap_filings / "bodies" / f"{row_id}.txt").read_text(encoding="utf-8") == payload


def test_gap_fill_hydrate_materializes_warm_lib_bodies_omitted_from_gap_index(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """eng-20270101-01 / 2cf58483b046652e: warm shard bodies hydrate when index lags."""
    from value_investor.research.overlay_refresh import _gap_fill_hydrate_library_cold_filing_bodies

    monkeypatch.chdir(tmp_path)
    ticker = "ASY.L"
    row_id = "warm_shard_only_body"
    lib_sources = (
        tmp_path / "docs" / "data" / "library" / "markets" / "aim" / "screen" / "research" / ticker
    ) / "sources"
    lib_filings = lib_sources / "filings"
    lib_bodies = lib_filings / "bodies"
    lib_bodies.mkdir(parents=True)
    body_text = (
        "AIM issuer annual report narrative with statutory accounts and disclosures. "
        "Revenue and operating profit under IFRS rules for memo cited-source replay. "
    )
    (lib_bodies / f"{row_id}.txt").write_text(body_text, encoding="utf-8")
    write_json(
        lib_filings / "filings_index.json",
        {
            "filings": [{"id": row_id, "has_body": True, "headline": "Annual report"}],
            "summary": {
                "total": 1,
                "with_body": 1,
                "period_coverage": {
                    "annual": {"total": 1, "with_body": 1},
                    "interim": {"total": 0, "with_body": 0},
                },
            },
        },
        compact=True,
    )

    gap_sources = tmp_path / "gap_asy" / "sources"
    gap_filings = gap_sources / "filings"
    gap_filings.mkdir(parents=True)
    write_json(
        gap_filings / "filings_index.json",
        {
            "filings": [],
            "summary": {
                "total": 0,
                "with_body": 0,
                "period_coverage": {
                    "annual": {"total": 0, "with_body": 0},
                    "interim": {"total": 0, "with_body": 0},
                },
            },
        },
        compact=True,
    )

    out = _gap_fill_hydrate_library_cold_filing_bodies(
        sources_dir=gap_sources,
        ticker=ticker,
        company_name="Asia Strategic",
        market="aim",
    )
    assert out.get("skipped") is False
    assert out["materialized"] == 1
    assert (gap_filings / "bodies" / f"{row_id}.txt").read_text(encoding="utf-8") == body_text
    assert out["index_rows_merged"] == 1
    assert out["with_body_after"] == 1
    gap_index = read_json(gap_filings / "filings_index.json")
    assert any(
        row.get("id") == row_id and row.get("has_body") for row in gap_index.get("filings") or []
    )


def test_gap_fill_hydrate_merges_nws_ax_lib_index_when_gap_index_empty(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """eng-20270102-02 / 2cf58483b046652e: ASX warm bodies reconcile index before commit."""
    from value_investor.research.overlay_refresh import _gap_fill_hydrate_library_cold_filing_bodies

    monkeypatch.chdir(tmp_path)
    ticker = "NWS.AX"
    row_id = "asx_warm_statutory_body"
    lib_sources = (
        tmp_path
        / "docs"
        / "data"
        / "library"
        / "markets"
        / "asx200"
        / "screen"
        / "research"
        / ticker
    ) / "sources"
    lib_filings = lib_sources / "filings"
    lib_bodies = lib_filings / "bodies"
    lib_bodies.mkdir(parents=True)
    body_text = (
        "News Corp Australia statutory financial report disclosure for the fiscal year. "
        "Revenue segments and operating income under listing rules for memo cite replay. "
    )
    (lib_bodies / f"{row_id}.txt").write_text(body_text, encoding="utf-8")
    write_json(
        lib_filings / "filings_index.json",
        {
            "filings": [
                {"id": row_id, "has_body": True, "headline": "Annual report", "period": "annual"}
            ],
            "summary": {
                "total": 1,
                "with_body": 1,
                "period_coverage": {
                    "annual": {"total": 1, "with_body": 1},
                    "interim": {"total": 0, "with_body": 0},
                },
            },
        },
        compact=True,
    )

    gap_sources = tmp_path / "gap_nws" / "sources"
    gap_filings = gap_sources / "filings"
    gap_filings.mkdir(parents=True)
    write_json(
        gap_filings / "filings_index.json",
        {"filings": [], "summary": {"total": 0, "with_body": 0}},
        compact=True,
    )

    out = _gap_fill_hydrate_library_cold_filing_bodies(
        sources_dir=gap_sources,
        ticker=ticker,
        company_name="News Corp",
        market="asx200",
    )
    assert out.get("skipped") is False
    assert out["materialized"] == 1
    assert out["index_rows_merged"] == 1
    assert out["with_body_after"] == 1


def test_gap_fill_universe_archive_hydrate_materializes_bodies_from_cold_pack(
    tmp_path: Path,
) -> None:
    """eng-20261226-07 / 1c855b1331d7883f: gap-fill copies universe archive pack bodies by URL."""
    from value_investor.research.overlay_refresh import (
        _gap_fill_hydrate_universe_archive_filing_bodies,
    )
    from value_investor.universe_filing_archive_isolation import ARCHIVE_LANE_BUDGET_ID
    from value_investor.universe_filing_archive_writer import write_cold_objects

    cold = tmp_path / "cold"
    ticker = "ARCH.US"
    market = "sp500"
    row_id = "archive_pack_gap_fill"
    filing_url = "https://example.test/archive/10-k"
    body_text = (
        "Archive Pack Corp annual report and financial statements for the fiscal year. "
        "Revenue increased and operating income reflects statutory disclosure under "
        "exchange rules. Management discussion of results and liquidity appears below. "
        "Consolidated balance sheet and cash flow from operations are included herein. "
        "Archive pack cold object after universe filing archive workflow timed out while "
        "ingest-improvement gap-closure runs in an isolated tmp dir without rememo spray."
    )
    write_cold_objects(
        market_id=market,
        ticker=ticker,
        unit_id="2026-W52:sp500",
        filings=[{"url": filing_url, "source": "sec", "title": "10-K"}],
        bodies={filing_url: body_text},
        cold_root=cold,
        budget_ids=[f"{ARCHIVE_LANE_BUDGET_ID}:sec"],
    )

    gap_sources = tmp_path / "gap_archive" / "sources"
    gap_filings = gap_sources / "filings"
    gap_filings.mkdir(parents=True)
    write_json(
        gap_filings / "filings_index.json",
        {
            "filings": [
                {
                    "id": row_id,
                    "has_body": False,
                    "headline": "10-K",
                    "url": filing_url,
                }
            ],
            "summary": {"with_body": 0},
        },
        compact=True,
    )

    out = _gap_fill_hydrate_universe_archive_filing_bodies(
        sources_dir=gap_sources,
        ticker=ticker,
        company_name="Archive Pack Corp",
        market=market,
        archive_cold_root=cold,
    )
    assert out.get("skipped") is False
    assert out["materialized"] == 1
    assert (gap_filings / "bodies" / f"{row_id}.txt").read_text(encoding="utf-8") == body_text
    index_after = json.loads((gap_filings / "filings_index.json").read_text(encoding="utf-8"))
    assert index_after["summary"]["with_body"] == 1


def test_install_gap_fill_peer_guard_wires_ch_parse_quality_hook() -> None:
    """eng-20261226-04 / e18a564f8c5d2b8c: overlay install must restore CH parse_quality wrapper."""
    import importlib

    from value_investor.research import gap_fill_sources
    from value_investor.research.overlay_refresh import (
        install_gap_fill_ch_parse_quality_refresh_hook,
        install_gap_fill_peer_manifest_scope_guard,
    )

    install_gap_fill_peer_manifest_scope_guard._installed = False  # type: ignore[attr-defined]
    install_gap_fill_ch_parse_quality_refresh_hook._installed = False  # type: ignore[attr-defined]
    importlib.reload(gap_fill_sources)
    install_gap_fill_peer_manifest_scope_guard()
    assert getattr(
        gap_fill_sources.prepare_gap_fill_source_pack,
        "_gap_fill_ch_parse_quality_hook",
        False,
    )


def test_gap_fill_ch_parse_quality_hook_enriches_after_overlay_wrap(tmp_path: Path) -> None:
    """eng-20261226-04: outermost overlay wrapper still calls CH parse_quality enrich."""
    from value_investor.engineering_sync import enrich_gap_fill_ch_refetch_parse_quality
    from value_investor.research.overlay_refresh import (
        install_gap_fill_ch_parse_quality_refresh_hook,
    )

    install_gap_fill_ch_parse_quality_refresh_hook._installed = False  # type: ignore[attr-defined]
    install_gap_fill_ch_parse_quality_refresh_hook()

    sources_dir = tmp_path / "sources"
    filings_dir = sources_dir / "filings"
    bodies_dir = filings_dir / "bodies"
    bodies_dir.mkdir(parents=True)
    row_id = "ch_enrich_wrap"
    ocr_body = "Strategic highlights " + ("fontsymbol garbled " * 40)
    (bodies_dir / f"{row_id}.txt").write_text(ocr_body, encoding="utf-8")
    write_json(
        filings_dir / "filings_index.json",
        {
            "summary": {"with_body": 1},
            "filings": [
                {
                    "id": row_id,
                    "source": "companies_house",
                    "has_body": True,
                    "body_path": str(bodies_dir / f"{row_id}.txt"),
                }
            ],
        },
        compact=True,
    )
    payload = {"ch_refetch": {"fetched": 1}, "instructions": "evidence_ladder"}
    enriched = enrich_gap_fill_ch_refetch_parse_quality(sources_dir, payload)
    assert enriched["ch_refetch"]["body_parse_quality"][0]["parse_quality"] == "ocr"


def test_gap_fill_should_refetch_ir_when_key_bodies_missing_despite_complete_ir_counts(
    tmp_path: Path,
) -> None:
    """eng-20261228-06 / b678c7c2443e9810: retry when flip-lag key bodies still absent."""
    from value_investor.research.overlay_refresh import (
        _gap_fill_retry_ir_allowlist_body_refresh,
        _gap_fill_should_refetch_ir_allowlist_bodies,
    )

    filings_dir = tmp_path / "filings"
    filings_dir.mkdir(parents=True)
    (filings_dir / "filings_index.json").write_text(
        json.dumps(
            {
                "summary": {
                    "total": 2,
                    "with_body": 0,
                    "period_coverage": {
                        "annual": {"total": 1, "with_body": 0},
                        "interim": {"total": 1, "with_body": 0},
                    },
                },
                "filings": [],
            }
        ),
        encoding="utf-8",
    )
    payload = {
        "body_refetch": {
            "fetched": 3,
            "note": "refetch_ir_allowlist_filing_bodies",
            "allowlist_count": 3,
        },
        "ir_refetch": {"fetched": 3, "allowlist_count": 3},
    }
    assert not _gap_fill_retry_ir_allowlist_body_refresh(payload)
    assert _gap_fill_should_refetch_ir_allowlist_bodies(
        payload,
        filings_dir=filings_dir,
        allowlist_count=3,
    )


@patch("value_investor.research.filings.reconcile_filings_index_body_flags")
@patch("value_investor.research.filings.refetch_ir_allowlist_filing_bodies")
def test_gap_fill_smi_prepare_merges_ir_allowlist_after_stale_empty_pack(
    mock_ir_filings: object,
    mock_reconcile: object,
    tmp_path: Path,
) -> None:
    """eng-20261228-06: CFR.SW-style stale gap_fill_source_map must still run IR closure refetch."""
    from value_investor.research.overlay_refresh import (
        install_gap_fill_ir_allowlist_filing_bodies_refresh_hook,
    )

    install_gap_fill_ir_allowlist_filing_bodies_refresh_hook._installed = False  # type: ignore[attr-defined]
    importlib.reload(gap_fill_sources)
    install_gap_fill_ir_allowlist_filing_bodies_refresh_hook()

    filings_dir = tmp_path / "filings"
    filings_dir.mkdir(parents=True)
    (filings_dir / "filings_index.json").write_text(
        json.dumps({"summary": {"total": 0, "with_body": 0}, "filings": []}),
        encoding="utf-8",
    )

    mock_reconcile.return_value = {"reconciled": 1}  # type: ignore[attr-defined]
    mock_ir_filings.return_value = {  # type: ignore[attr-defined]
        "fetched": 2,
        "with_body_after": 2,
        "note": "refetch_ir_allowlist_filing_bodies",
    }

    ir_urls = [
        "https://www.richemont.com/media/ud3bety3/richemont-fy26-annual-report.pdf",
        "https://www.richemont.com/media/w0abjnh4/richemont-fy27-interim-report-en.pdf",
    ]
    patches = _stub_gap_fill_refetches() + (
        patch(
            "value_investor.research.gap_fill_sources.fetch_filings_ir_allowlist",
            return_value=[{"url": url} for url in ir_urls],
        ),
        patch(
            "value_investor.research.gap_fill_sources.merge_ir_allowlist_filings",
            side_effect=gap_fill_sources.merge_ir_allowlist_filings,
        ),
        patch(
            "value_investor.research.gap_fill_sources.refetch_ir_allowlist_filing_bodies",
            return_value={"fetched": 0, "note": "refetch_ir_allowlist_filing_bodies"},
        ),
    )
    for stub in patches:
        stub.start()
    try:
        pack = gap_fill_sources.prepare_gap_fill_source_pack(
            ticker="CFR.SW",
            company_name="Compagnie Financière Richemont SA",
            sources_dir=tmp_path,
            open_questions=["Richemont statutory PDF bodies"],
            market="smi",
        )
    finally:
        for stub in reversed(patches):
            stub.stop()

    mock_ir_filings.assert_called_once()  # type: ignore[attr-defined]
    assert pack["ir_allowlist_body_refresh"]["mandatory"] is True
    assert pack["ir_allowlist_body_refresh"]["fetched"] == 2
    assert pack["ir_refetch"]["allowlist_count"] == 2


def test_is_catalogue_handoff_sources_dir_recognizes_explorer_tree(tmp_path: Path) -> None:
    from value_investor.research.overlay_refresh import _is_catalogue_handoff_sources_dir

    sources = tmp_path / "docs/data/library/catalogue_explorer/research/GIMB_BR/sources"
    sources.mkdir(parents=True)
    assert _is_catalogue_handoff_sources_dir(sources)
    library_shard = tmp_path / "docs/data/library/markets/dax/screen/research/IFX.DE/sources"
    library_shard.mkdir(parents=True)
    assert not _is_catalogue_handoff_sources_dir(library_shard)


@patch("value_investor.research.overlay_refresh.install_gap_fill_peer_manifest_scope_guard")
@patch("value_investor.research.gap_fill_sources.deepen_thin_filings_if_needed")
def test_catalogue_handoff_ingest_runs_gap_fill_deepen(
    mock_deepen: object,
    _mock_guard: object,
    tmp_path: Path,
) -> None:
    """eng-20261231-04 / 9a35e3633b34cb6f: handoff ingest chains gap-closure deepen."""
    import importlib

    from value_investor.research import ingest as ingest_mod
    from value_investor.research.overlay_refresh import (
        install_catalogue_handoff_gap_fill_deepen_hook,
    )

    importlib.reload(ingest_mod)
    install_catalogue_handoff_gap_fill_deepen_hook._installed = False  # type: ignore[attr-defined]

    def _thin_ingest(**_kwargs: object) -> dict[str, object]:
        return {"filings_summary": {"with_body": 0, "total": 4}}

    ingest_mod.ingest_research_sources = _thin_ingest  # type: ignore[assignment]
    install_catalogue_handoff_gap_fill_deepen_hook()

    mock_deepen.return_value = {  # type: ignore[attr-defined]
        "skipped": False,
        "with_body_before": 0,
        "with_body_after": 2,
        "improved": True,
    }

    sources = tmp_path / "library/catalogue_explorer/research/GIMB_BR/sources"
    filings = sources / "filings"
    filings.mkdir(parents=True)
    write_json(
        filings / "filings_index.json",
        {"summary": {"with_body": 2, "total": 4}},
        compact=True,
    )

    out = ingest_mod.ingest_research_sources(
        ticker="GIMB.BR",
        company_name="Gimbernat SA",
        screening_snapshot={"ticker": "GIMB.BR", "signal": "buy"},
        sources_dir=sources,
        market=None,
        include_filings=True,
    )

    mock_deepen.assert_called_once()  # type: ignore[attr-defined]
    assert out["filings_deepen"]["improved"] is True
    assert out["filings_summary"]["with_body"] == 2


@patch("value_investor.research.gap_fill_sources.deepen_thin_filings_if_needed")
def test_catalogue_handoff_library_reuse_runs_gap_fill_deepen(
    mock_deepen: object,
    tmp_path: Path,
) -> None:
    """eng-20270102-05 / 9a35e3633b34cb6f: reused library filings must still gap-closure deepen."""
    from value_investor.catalogue_explorer import default_full_ingest
    from value_investor.research.overlay_refresh import (
        install_catalogue_handoff_gap_fill_deepen_hook,
    )

    install_catalogue_handoff_gap_fill_deepen_hook._installed = False  # type: ignore[attr-defined]
    install_catalogue_handoff_gap_fill_deepen_hook()

    lib_root = tmp_path / "library"
    filings = (
        lib_root / "markets" / "bel20" / "screen" / "research" / "GIMB.BR" / "sources" / "filings"
    )
    filings.mkdir(parents=True)
    (filings / "filings_index.json").write_text(
        json.dumps({"summary": {"total": 4, "with_body": 0}}),
        encoding="utf-8",
    )

    mock_deepen.return_value = {  # type: ignore[attr-defined]
        "skipped": False,
        "with_body_before": 0,
        "with_body_after": 2,
        "improved": True,
    }

    out = default_full_ingest(
        {"ticker": "GIMB_BE_EQ", "shortName": "Gimbernat SA", "home_yahoo": "GIMB.BR"},
        {"signal": "buy"},
        lib_root,
    )

    assert out["reused_library_filings"] is True
    mock_deepen.assert_called_once()  # type: ignore[attr-defined]
    assert out["filings_deepen"]["improved"] is True


def _aim_library_earnings_gap_fixture(
    library_root: Path,
    *,
    ticker: str = "KETL.L",
    earnings_growth: float = 0.08,
) -> Path:
    """Minimal aim shard: screen row missing earnings_growth, metrics + research bind."""
    import csv

    market = "aim"
    screen = library_root / "markets" / market / "screen"
    metrics_dir = library_root / "markets" / market / "metrics"
    screen.mkdir(parents=True)
    metrics_dir.mkdir(parents=True)
    (metrics_dir / "latest.json").write_text(
        json.dumps([{"ticker": ticker, "earnings_growth": earnings_growth, "trailing_pe": 12}]),
        encoding="utf-8",
    )
    with (screen / "latest_signals.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=["ticker", "signal", "earnings_growth"])
        writer.writeheader()
        writer.writerow({"ticker": ticker, "signal": "buy", "earnings_growth": ""})
    sources = screen / "research" / ticker / "sources"
    filings = sources / "filings"
    filings.mkdir(parents=True)
    write_json(
        filings / "filings_index.json",
        {"summary": {"total": 1, "with_body": 1}, "filings": []},
        compact=True,
    )
    return sources


def test_refresh_library_earnings_growth_on_gap_fill_from_metrics(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """eng-20261231-21 / 7afaab6495bfe4ab: gap-fill stamps library earnings_growth from metrics."""
    import csv

    from value_investor.research.overlay_refresh import _refresh_library_earnings_growth_on_gap_fill

    monkeypatch.setattr(
        "value_investor.research.overlay_refresh._DEFAULT_LIBRARY_ROOT",
        tmp_path,
    )
    ticker = "KETL.L"
    sources = _aim_library_earnings_gap_fixture(tmp_path, ticker=ticker, earnings_growth=0.08)
    refresh = _refresh_library_earnings_growth_on_gap_fill(
        ticker=ticker,
        market="aim",
        sources_dir=sources,
    )
    assert refresh.get("skipped") is False
    assert int(refresh.get("signals_updated") or 0) == 1
    rows = list(
        csv.DictReader(
            (tmp_path / "markets" / "aim" / "screen" / "latest_signals.csv").open(encoding="utf-8")
        )
    )
    assert float(rows[0]["earnings_growth"]) == pytest.approx(0.08)


@patch(
    "value_investor.research.library_earnings_growth_backfill._fetch_yahoo_earnings_growth",
    return_value=None,
)
def test_gap_fill_prepare_library_earnings_growth_backfill_hook(
    _mock_yahoo: object,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """eng-20261231-21: prepare_gap_fill_source_pack exports library_earnings_growth_backfill."""
    import csv
    import importlib

    from value_investor.research import gap_fill_sources
    from value_investor.research.overlay_refresh import (
        install_gap_fill_library_earnings_growth_backfill_hook,
    )

    monkeypatch.setattr(
        "value_investor.research.overlay_refresh._DEFAULT_LIBRARY_ROOT",
        tmp_path,
    )
    ticker = "RWS.L"
    committed_sources = _aim_library_earnings_gap_fixture(
        tmp_path, ticker=ticker, earnings_growth=0.05
    )
    isolated = tmp_path / "gap_pack" / "sources"
    isolated.mkdir(parents=True)

    install_gap_fill_library_earnings_growth_backfill_hook._installed = False  # type: ignore[attr-defined]
    importlib.reload(gap_fill_sources)
    install_gap_fill_library_earnings_growth_backfill_hook()

    stubs = _stub_gap_fill_refetches()
    for stub in stubs:
        stub.start()
    try:
        pack = gap_fill_sources.prepare_gap_fill_source_pack(
            ticker=ticker,
            company_name="RWS Holdings plc",
            sources_dir=isolated,
            open_questions=["sector earnings breadth"],
            market="aim",
        )
    finally:
        for stub in reversed(stubs):
            stub.stop()

    backfill = pack.get("library_earnings_growth_backfill") or {}
    assert backfill.get("skipped") is False
    assert int(backfill.get("signals_updated") or 0) == 1
    rows = list(
        csv.DictReader(
            (tmp_path / "markets" / "aim" / "screen" / "latest_signals.csv").open(encoding="utf-8")
        )
    )
    assert float(rows[0]["earnings_growth"]) == pytest.approx(0.05)
    assert committed_sources.is_dir()


def _library_earnings_gap_screen_only(
    library_root: Path,
    *,
    market: str,
    ticker: str,
) -> Path:
    """Screen shard with no committed research bindings (cold P1 earnings_growth gap)."""
    import csv

    screen = library_root / "markets" / market / "screen"
    screen.mkdir(parents=True)
    with (screen / "latest_signals.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=["ticker", "signal", "earnings_growth"])
        writer.writeheader()
        writer.writerow({"ticker": ticker, "signal": "hold", "earnings_growth": ""})
    isolated = library_root / "gap_pack" / market / ticker / "sources"
    isolated.mkdir(parents=True)
    return isolated


@patch(
    "value_investor.research.library_earnings_growth_backfill._fetch_yahoo_earnings_growth",
    return_value=None,
)
def test_refresh_library_earnings_growth_cold_shard_from_isolated_financials_eng_20270102_01(
    _mock_yahoo: object,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """eng-20270102-01 / 7afaab6495bfe4ab: DAX gap-fill syncs annual EPS without filings_index."""
    import csv

    from value_investor.research.overlay_refresh import _refresh_library_earnings_growth_on_gap_fill

    monkeypatch.setattr(
        "value_investor.research.overlay_refresh._DEFAULT_LIBRARY_ROOT",
        tmp_path,
    )
    ticker = "VOW3.DE"
    market = "dax"
    isolated = _library_earnings_gap_screen_only(tmp_path, market=market, ticker=ticker)
    write_json(
        isolated / "financials_annual.json",
        {
            "ticker": ticker,
            "income_statement": {
                "2024": {"Diluted EPS": 10.0},
                "2025": {"Diluted EPS": 11.0},
            },
        },
        compact=True,
    )
    refresh = _refresh_library_earnings_growth_on_gap_fill(
        ticker=ticker,
        market=market,
        sources_dir=isolated,
    )
    assert refresh.get("skipped") is False
    assert refresh.get("synced_financials") is True
    assert int(refresh.get("signals_updated") or 0) == 1
    assert int(refresh.get("from_annual_eps") or 0) == 1
    rows = list(
        csv.DictReader(
            (tmp_path / "markets" / market / "screen" / "latest_signals.csv").open(encoding="utf-8")
        )
    )
    assert float(rows[0]["earnings_growth"]) == pytest.approx(0.1)


@patch(
    "value_investor.research.library_earnings_growth_backfill._fetch_yahoo_earnings_growth",
    return_value=None,
)
def test_refresh_library_earnings_growth_euro_stoxx_cold_shard_eng_20270102_01(
    _mock_yahoo: object,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """eng-20270102-01: euro_stoxx50 names backfill when only latest_signals binds the shard."""
    import csv

    from value_investor.research.overlay_refresh import _refresh_library_earnings_growth_on_gap_fill

    monkeypatch.setattr(
        "value_investor.research.overlay_refresh._DEFAULT_LIBRARY_ROOT",
        tmp_path,
    )
    ticker = "SAN.PA"
    market = "euro_stoxx50"
    isolated = _library_earnings_gap_screen_only(tmp_path, market=market, ticker=ticker)
    metrics_dir = tmp_path / "markets" / market / "metrics"
    metrics_dir.mkdir(parents=True)
    (metrics_dir / "latest.json").write_text(
        json.dumps([{"ticker": ticker, "earnings_growth": -0.02, "trailing_pe": 9.5}]),
        encoding="utf-8",
    )
    refresh = _refresh_library_earnings_growth_on_gap_fill(
        ticker=ticker,
        market=market,
        sources_dir=isolated,
    )
    assert refresh.get("skipped") is False
    assert int(refresh.get("from_metrics") or 0) == 1
    rows = list(
        csv.DictReader(
            (tmp_path / "markets" / market / "screen" / "latest_signals.csv").open(encoding="utf-8")
        )
    )
    assert float(rows[0]["earnings_growth"]) == pytest.approx(-0.02)


def _gap_fill_key_bodies_ready_index(tmp_path: Path) -> Path:
    filings = tmp_path / "filings"
    filings.mkdir(parents=True)
    write_json(
        filings / "filings_index.json",
        {
            "summary": {
                "total": 2,
                "with_body": 2,
                "period_coverage": {
                    "annual": {"total": 1, "with_body": 1},
                    "interim": {"total": 1, "with_body": 1},
                },
            },
            "filings": [],
        },
        compact=True,
    )
    return filings


def test_gap_fill_skip_ir_allowlist_when_hydrate_and_key_bodies_ready_eng_20270101_08(
    tmp_path: Path,
) -> None:
    """eng-20270101-08 / 04d8be864de3299d: hydrate packs must not re-fetch mandatory IR bodies."""
    from value_investor.research.overlay_refresh import _gap_fill_should_refetch_ir_allowlist_bodies

    filings_dir = _gap_fill_key_bodies_ready_index(tmp_path)
    hydrate_payload = {
        "ch_refetch": {},
        "body_refetch": {
            "fetched": 4,
            "note": "library_cold_and_universe_archive_body_hydrate",
        },
        "ir_refetch": {"fetched": 0, "allowlist_count": 3},
    }
    assert not _gap_fill_should_refetch_ir_allowlist_bodies(
        hydrate_payload,
        filings_dir=filings_dir,
        allowlist_count=3,
    )


def test_gap_fill_skip_regional_ladder_when_key_bodies_ready_eng_20261231_20(
    tmp_path: Path,
) -> None:
    """eng-20261231-20 / 04d8be864de3299d: skip heavy regional refetch when key bodies ready."""
    from value_investor.research.overlay_refresh import (
        _gap_fill_retry_euro_primary_body_refresh,
        _gap_fill_retry_exchange_filing_bodies_refresh,
        _gap_fill_retry_uk_primary_body_refresh,
    )

    filings_dir = _gap_fill_key_bodies_ready_index(tmp_path)
    hydrate_payload = {
        "ch_refetch": {},
        "body_refetch": {
            "fetched": 3,
            "note": "library_cold_filing_bodies_hydrate",
        },
    }
    assert not _gap_fill_retry_uk_primary_body_refresh(
        hydrate_payload,
        filings_dir=filings_dir,
    )

    catalogue_handoff = {
        "body_refetch": {
            "fetched": 2,
            "note": "refetch_missing_filing_bodies",
            "ticker": "GIMB.BR",
        }
    }
    assert not _gap_fill_retry_euro_primary_body_refresh(
        catalogue_handoff,
        market=None,
        ticker="GIMB.BR",
        filings_dir=filings_dir,
    )

    thin_exchange = {
        "ch_refetch": {},
        "body_refetch": {
            "fetched": 2,
            "note": "refetch_missing_filing_bodies",
            "ticker": "MRU.TO",
        },
    }
    assert not _gap_fill_retry_exchange_filing_bodies_refresh(
        thin_exchange,
        ladder_note="refetch_tsx_exchange_filing_bodies",
        refresh_key="tsx_exchange_body_refresh",
        filings_dir=filings_dir,
    )


def test_gap_fill_still_retries_regional_ladder_when_key_bodies_missing(
    tmp_path: Path,
) -> None:
    """eng-20261231-20: partial prepare must still deepen when flip-lag key bodies absent."""
    from value_investor.research.overlay_refresh import _gap_fill_retry_euro_primary_body_refresh
    from value_investor.storage import write_json as wj

    filings = tmp_path / "thin_filings"
    filings.mkdir()
    wj(
        filings / "filings_index.json",
        {
            "summary": {
                "total": 1,
                "with_body": 1,
                "period_coverage": {"annual": {"total": 1, "with_body": 0}},
            },
            "filings": [],
        },
        compact=True,
    )
    assert _gap_fill_retry_euro_primary_body_refresh(
        {
            "body_refetch": {
                "fetched": 2,
                "note": "refetch_missing_filing_bodies",
            }
        },
        market=None,
        ticker="GIMB.BR",
        filings_dir=filings,
    )

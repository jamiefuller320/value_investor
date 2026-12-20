"""Regression tests for overlay_refresh gap-fill hooks (companion to overlay_refresh.py)."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest


def _stub_gap_fill_refetches() -> tuple:
    """Patch noisy gap-fill refetch helpers for isolated US FCF source refresh tests."""
    return (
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

    mock_sec.assert_called_once_with(ticker="GM", sources_dir=tmp_path)  # type: ignore[attr-defined]
    mock_yahoo.assert_called_once_with(ticker="GM", sources_dir=tmp_path)  # type: ignore[attr-defined]
    assert pack["sec_companyfacts_refresh"]["written"] is True
    assert pack["yahoo_cashflow_metrics_refresh"]["updated"] is True

    saved = json.loads((tmp_path / "gap_fill_source_map.json").read_text(encoding="utf-8"))
    assert saved["sec_companyfacts_refresh"]["latest_free_cashflow"] == pytest.approx(
        2_800_000_000.0
    )
    assert "sec_companyfacts_refresh" in saved.get("instructions", "")


@patch("value_investor.research.filings.refresh_sources_yahoo_cashflow_metrics")
@patch("value_investor.research.sec_companyfacts.refresh_sec_companyfacts_source")
def test_gap_fill_uk_prepare_skips_sec_companyfacts_refresh(
    mock_sec: object,
    mock_yahoo: object,
    tmp_path: Path,
) -> None:
    from value_investor.research import gap_fill_sources
    from value_investor.research.overlay_refresh import (
        install_gap_fill_sec_companyfacts_refresh_hook,
    )

    install_gap_fill_sec_companyfacts_refresh_hook()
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
    mock_yahoo.assert_not_called()  # type: ignore[attr-defined]
    assert "sec_companyfacts_refresh" not in pack


def test_stamp_preserves_fcf_basis_overlay_when_overlay_omits_flag(tmp_path: Path) -> None:
    from value_investor.research.overlay_refresh import stamp_p1_live_inputs

    original = {"ticker": "GM", "fcf_basis_overlay": True, "fcf_definition_divergence": True}
    updated = stamp_p1_live_inputs(original, {"ticker": "GM"}, research_root=None)
    assert updated["fcf_basis_overlay"] is True


@patch("value_investor.research.xbrl_annual_eps.refresh_xbrl_annual_eps")
@patch("value_investor.research.filings.ingest_filings")
@patch("value_investor.research.filings.refetch_euro_filings_primary_bodies")
@patch("value_investor.research.overlay_refresh._ir_allowlist_on_blocked_host", return_value=True)
def test_gap_fill_euro_prepare_refetches_esef_when_ir_host_blocked(
    mock_blocked: object,
    mock_euro_primary: object,
    mock_ingest: object,
    mock_xbrl: object,
    tmp_path: Path,
) -> None:
    """eng-20261220-04: euro gap-fill must use ESEF alternatives when IR hosts block cloud fetches."""
    from value_investor.research import gap_fill_sources
    from value_investor.research.overlay_refresh import install_gap_fill_euro_esef_alternative_hook

    install_gap_fill_euro_esef_alternative_hook()
    mock_euro_primary.return_value = {  # type: ignore[attr-defined]
        "fetched": 2,
        "with_body_after": 4,
        "note": "refetch_euro_filings_primary_bodies",
    }
    mock_ingest.return_value = {  # type: ignore[attr-defined]
        "filings_summary": {"with_body": 4},
        "filings_regime": "euro_filings",
    }
    mock_xbrl.return_value = {"ticker": "KPN.AS", "network": True}  # type: ignore[attr-defined]

    stubs = _stub_gap_fill_refetches()
    for stub in stubs:
        stub.start()
    try:
        pack = gap_fill_sources.prepare_gap_fill_source_pack(
            ticker="KPN.AS",
            company_name="Koninklijke KPN N.V.",
            sources_dir=tmp_path,
            open_questions=["annual report bodies"],
            market="aex",
        )
    finally:
        for stub in reversed(stubs):
            stub.stop()

    mock_blocked.assert_called_once_with("KPN.AS")  # type: ignore[attr-defined]
    mock_euro_primary.assert_called_once()  # type: ignore[attr-defined]
    mock_ingest.assert_called_once()  # type: ignore[attr-defined]
    mock_xbrl.assert_called_once()  # type: ignore[attr-defined]
    assert pack["euro_primary_refetch"]["fetched"] == 2
    assert pack["body_refetch"]["fetched"] == 2
    assert pack["xbrl_annual_eps_refresh"]["network"] is True

    saved = json.loads((tmp_path / "gap_fill_source_map.json").read_text(encoding="utf-8"))
    assert "esef_direct bodies" in saved.get("instructions", "")


@patch("value_investor.research.xbrl_annual_eps.refresh_xbrl_annual_eps")
@patch("value_investor.research.filings.ingest_filings")
@patch("value_investor.research.filings.refetch_euro_filings_primary_bodies")
@patch("value_investor.research.overlay_refresh._ir_allowlist_on_blocked_host", return_value=False)
def test_gap_fill_us_prepare_skips_euro_esef_hook(
    mock_blocked: object,
    mock_euro_primary: object,
    mock_ingest: object,
    mock_xbrl: object,
    tmp_path: Path,
) -> None:
    from value_investor.research import gap_fill_sources
    from value_investor.research.overlay_refresh import install_gap_fill_euro_esef_alternative_hook

    install_gap_fill_euro_esef_alternative_hook()
    stubs = _stub_gap_fill_refetches()
    for stub in stubs:
        stub.start()
    try:
        pack = gap_fill_sources.prepare_gap_fill_source_pack(
            ticker="GM",
            company_name="General Motors",
            sources_dir=tmp_path,
            open_questions=["FCF"],
            market="sp500",
        )
    finally:
        for stub in reversed(stubs):
            stub.stop()

    mock_euro_primary.assert_not_called()  # type: ignore[attr-defined]
    mock_ingest.assert_not_called()  # type: ignore[attr-defined]
    mock_xbrl.assert_not_called()  # type: ignore[attr-defined]
    assert "euro_primary_refetch" not in pack

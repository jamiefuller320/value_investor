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

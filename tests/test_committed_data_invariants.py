"""Tests for committed dashboard data invariant helpers."""

from __future__ import annotations

import json
from pathlib import Path

from value_investor.committed_data_invariants import (
    COMMITTED_DATA_INVARIANTS_OPS_TITLE,
    assert_publish_cohesion_gate,
    assess_committed_data_invariants,
    find_published_verdict_inflation,
)
from value_investor.ops_monitor import check_committed_data_invariants


def _write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


def test_find_published_verdict_inflation_flags_neutral_memo_as_accumulate(tmp_path: Path):
    data = tmp_path / "docs" / "data"
    committed = data / "research" / "VSVS.L"
    _write_json(
        committed / "research.json",
        {"ticker": "VSVS.L", "research_verdict": "neutral"},
    )
    _write_json(
        data / "latest.json",
        {
            "research": [{"ticker": "VSVS.L", "research_verdict": "neutral"}],
            "reports": [{"ticker": "VSVS.L", "research_verdict": "accumulate"}],
        },
    )
    inflated = find_published_verdict_inflation(data_dir=data)
    assert inflated == ["VSVS.L"]


def test_assert_publish_cohesion_gate_blocks_inflation(tmp_path: Path):
    data = tmp_path / "docs" / "data"
    committed = data / "research" / "AO.L"
    _write_json(committed / "research.json", {"ticker": "AO.L", "research_verdict": "pass"})
    _write_json(
        data / "latest.json",
        {
            "research": [{"ticker": "AO.L", "research_verdict": "pass"}],
            "reports": [{"ticker": "AO.L", "research_verdict": "accumulate"}],
        },
    )
    try:
        assert_publish_cohesion_gate(data_dir=data, repo_root=tmp_path)
    except ValueError as exc:
        assert "verdict_inflation" in str(exc) or "AO.L" in str(exc)
    else:
        raise AssertionError("expected publish gate to fail")


def test_assess_committed_data_invariants_ok_on_clean_triangle(tmp_path: Path):
    data = tmp_path / "docs" / "data"
    committed = data / "research" / "AAA.L"
    _write_json(committed / "research.json", {"ticker": "AAA.L", "research_verdict": "accumulate"})
    _write_json(
        data / "latest.json",
        {
            "research": [{"ticker": "AAA.L", "research_verdict": "accumulate"}],
            "reports": [{"ticker": "AAA.L", "research_verdict": "accumulate"}],
        },
    )
    report = assess_committed_data_invariants(repo_root=tmp_path, skip_pound_caps=True)
    assert report.ok


def test_ingest_research_sources_clamps_stale_report_verdict_to_memo(tmp_path: Path, monkeypatch):
    """Regression: source re-ingest must not inflate screening_snapshot above the memo."""
    from value_investor.research.ingest import ingest_research_sources

    data = tmp_path / "docs" / "data"
    sources_dir = data / "research" / "MAB.L" / "sources"
    sources_dir.mkdir(parents=True)
    _write_json(
        sources_dir.parent / "research.json",
        {"ticker": "MAB.L", "research_verdict": "neutral"},
    )
    _write_json(
        sources_dir / "screening_snapshot.json",
        {"ticker": "MAB.L", "signal": "hold", "research_verdict": "neutral"},
    )
    _write_json(
        data / "latest.json",
        {
            "research": [{"ticker": "MAB.L", "research_verdict": "neutral"}],
            "reports": [{"ticker": "MAB.L", "research_verdict": "neutral"}],
        },
    )

    def _fake_financials(_ticker: str):
        return {"ticker": "MAB.L", "cash_flow": {}, "cashflow_metrics": {}}

    monkeypatch.setattr(
        "value_investor.research.ingest.fetch_annual_financials",
        _fake_financials,
    )
    monkeypatch.setattr(
        "value_investor.research.ingest.enrich_screening_snapshot_with_yahoo_quarterly",
        lambda snapshot, _financials: dict(snapshot),
    )
    monkeypatch.setattr(
        "value_investor.research.ingest.fetch_yfinance_news",
        lambda _ticker: [],
    )
    monkeypatch.setattr(
        "value_investor.research.ingest.fetch_google_news_rss",
        lambda *_args, **_kwargs: [],
    )

    ingest_research_sources(
        ticker="MAB.L",
        company_name="Mitchells & Butlers plc",
        screening_snapshot={
            "ticker": "MAB.L",
            "signal": "hold",
            "research_verdict": "accumulate",
        },
        sources_dir=sources_dir,
        include_filings=False,
    )
    written = json.loads((sources_dir / "screening_snapshot.json").read_text(encoding="utf-8"))
    assert written["research_verdict"] == "neutral"
    inflated = find_published_verdict_inflation(data_dir=data)
    assert inflated == []


def test_ops_monitor_finding_uses_stable_title(tmp_path: Path):
    data = tmp_path / "docs" / "data"
    committed = data / "research" / "BBB.L"
    _write_json(committed / "research.json", {"ticker": "BBB.L", "research_verdict": "caution"})
    _write_json(
        data / "latest.json",
        {
            "research": [{"ticker": "BBB.L", "research_verdict": "caution"}],
            "reports": [{"ticker": "BBB.L", "research_verdict": "accumulate"}],
        },
    )
    findings = check_committed_data_invariants(repo_root=tmp_path)
    assert len(findings) == 1
    assert findings[0].title == COMMITTED_DATA_INVARIANTS_OPS_TITLE
    assert findings[0].severity == "warn"
    assert findings[0].auto_fixable is False

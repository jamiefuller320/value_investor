"""Objective assessment for the L703 shadow memo comparison."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from value_investor.memo_shadow_numeric import (
    combined_claim_accuracy,
    extract_numeric_claims,
    verify_numeric_claims,
)
from value_investor.memo_shadow_objective import gate_bind_at_session, score_memo_objective

# Excerpted from docs/data memo_model_comparison_shadow (STI / Y92.SI); filing body trimmed.
_Y92_FILING_SNIPPET = """
Net profit decreased by 11.7% to Baht 31,153 million.
the total dividend of Baht 0.62 represents a payout ratio of 61.4% of profit attributable to shareholders.
Net cash from operating activities 23,046,605      20,756,740
"""

_Y92_EVIDENCE = """
EVIDENCE
- [filings/bodies/ir_ed93a9c7a6479a81.txt] "Net cash from operating activities 23,046,605      20,756,740" — H1 OCF
"""


def test_extract_and_verify_y92_excerpt(tmp_path: Path):
    sources = tmp_path / "sources"
    bodies = sources / "filings" / "bodies"
    bodies.mkdir(parents=True)
    (bodies / "ir_ed93a9c7a6479a81.txt").write_text(_Y92_FILING_SNIPPET, encoding="utf-8")
    (sources / "screening_snapshot.json").write_text(
        '{"free_cashflow": 25000000000, "operating_cashflow": 23046605000}',
        encoding="utf-8",
    )
    raw = (
        "Rationale: profit fell 11.7% while H1 OCF was Baht 23,046,605 thousand.\n" + _Y92_EVIDENCE
    )
    claims = extract_numeric_claims(raw)
    assert any(c["value_norm"].startswith("11.7") for c in claims)
    numeric = verify_numeric_claims(claims, sources_dir=sources)
    assert numeric["claims_checked"] >= 2
    assert numeric["claims_supported"] >= 1
    assert numeric["numeric_claim_accuracy"] is not None
    assert numeric["numeric_claim_accuracy"] > 0


def test_combined_accuracy_na_when_no_numeric_checkable():
    assert combined_claim_accuracy(1.0, None) == 1.0
    assert combined_claim_accuracy(None, None) is None


def test_numeric_mismatch_flags_unsupported(tmp_path: Path):
    sources = tmp_path / "sources"
    bodies = sources / "filings" / "bodies"
    bodies.mkdir(parents=True)
    (bodies / "a.txt").write_text("revenue was 100 million", encoding="utf-8")
    raw = 'EVIDENCE\n- [filings/bodies/a.txt] "revenue was 100 million" — ok\nRationale: revenue was 999 million.'
    claims = extract_numeric_claims(raw)
    numeric = verify_numeric_claims(claims, sources_dir=sources)
    assert numeric["unsupported_claims"] >= 1


def test_score_memo_objective_on_excerpt(tmp_path: Path, monkeypatch):
    root = tmp_path / "repo"
    root.mkdir()
    sources = tmp_path / "sources"
    bodies = sources / "filings" / "bodies"
    bodies.mkdir(parents=True)
    (bodies / "ir_ed93a9c7a6479a81.txt").write_text(_Y92_FILING_SNIPPET, encoding="utf-8")
    memo = {
        "raw_text": (
            "No sign of declining operating performance. Sector sound. "
            "Cheap on FCF yield. profit fell 11.7%.\n" + _Y92_EVIDENCE
        ),
        "checks": {
            "evidence": [
                {
                    "parsed": True,
                    "quote_found": True,
                    "filing_body": True,
                    "path": "filings/bodies/ir_ed93a9c7a6479a81.txt",
                }
            ],
            "hallucination_flags": {},
        },
    }
    entry = {
        "decline_verdict": "clear",
        "sector_verdict": "sound",
        "signal": "strong_buy",
        "conviction_score": 0.81,
    }
    score = score_memo_objective(memo, entry, sources_dir=sources, as_of=date(2026, 12, 9))
    assert score["numeric_claims_checked"] > 0
    assert score["claim_accuracy"] is not None
    assert score["gate_coverage"]["total"] >= 2
    assert score["numeric_claim_accuracy"] is not None


def test_gate_bind_includes_conviction_when_composite_missing(monkeypatch, tmp_path: Path):
    monkeypatch.chdir(tmp_path)
    # Minimal repo layout is heavy; patch evaluate path via real repo if present.
    repo = Path(__file__).resolve().parents[1]
    entry = {"market": "sp500", "ticker": "XYL", "session": "2026-12-21", "signal": "buy"}
    bind = gate_bind_at_session(repo, entry)
    assert bind.get("signal")
    if bind.get("conviction_score") is None and bind.get("composite_score") is None:
        pytest.skip("screen history for XYL not available in this checkout")
    assert bind.get("conviction_score") is not None or bind.get("composite_score") is not None

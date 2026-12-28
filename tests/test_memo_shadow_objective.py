"""Objective assessment for the L703 shadow memo comparison."""

from __future__ import annotations

from value_investor.memo_shadow_objective import score_memo_objective


def test_score_memo_objective_uses_checks_and_gate_bind():
    memo = {
        "raw_text": (
            "No sign of declining operating performance. Sector conditions sound. "
            "Composite score 0.81 supports cheapness. RSI 14 at 32.1."
        ),
        "checks": {
            "evidence": [
                {
                    "parsed": True,
                    "quote_found": True,
                    "filing_body": True,
                    "path": "filings/bodies/a.txt",
                }
            ],
            "numbers": [{"checkable": True, "found": True, "metric": "net debt", "value": "410"}],
            "hallucination_flag_total": 0,
            "numbers_found": 1,
        },
    }
    entry = {
        "decline_verdict": "clear",
        "sector_verdict": "sound",
        "rsi_14": 32.1,
        "composite_score": 0.81,
    }
    score = score_memo_objective(memo, entry)
    assert score["claim_accuracy"] > 0
    assert score["hallucination_count"] == 0
    assert score["gate_coverage"]["total"] >= 2
    assert score["outcome_alignment"]["status"] == "pending_episodes"
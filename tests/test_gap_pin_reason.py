"""Parity for shared gap-pin reason classification."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from value_investor.gap_pin_reason import GAP_PIN_GAP_REASONS, classify_gap_pin_reason
from value_investor.ingest_gap_closure import _gap_row_pin_reason
from value_investor.research.ingest_improvement import IngestImprovementTarget


@pytest.mark.parametrize(
    ("total", "with_body", "iwb", "expected"),
    [
        (0, 0, 0, "unmeasured"),
        (0, 0, 5, "unmeasured"),
        (7, 0, 0, "zero_body"),
        (2, 1, 1, "indexed_without_body"),
        (10, 3, 2, "indexed_without_body"),
        (10, 2, 0, "thin_bodies"),
        (4, 2, 0, "thin_bodies"),
        (6, 3, 0, "maintain"),
        (10, 5, 0, "maintain"),
        (100, 50, 0, "maintain"),
        (100, 49, 0, "thin_bodies"),
    ],
)
def test_classify_gap_pin_reason_cases(total: int, with_body: int, iwb: int, expected: str):
    assert (
        classify_gap_pin_reason(
            filings_total=total,
            filings_with_body=with_body,
            indexed_without_body=iwb,
        )
        == expected
    )
    row = SimpleNamespace(
        filings_total=total,
        filings_with_body=with_body,
        indexed_without_body=iwb,
        reason="",
    )
    assert _gap_row_pin_reason(row) == expected
    target = IngestImprovementTarget(
        ticker="X.L",
        name="X",
        signal="buy",
        filings_total=total,
        filings_with_body=with_body,
        indexed_without_body=iwb,
        priority_score=0.0,
    )
    assert _gap_row_pin_reason(target) == expected


def test_gap_row_pin_reason_explicit_reason_wins():
    row = SimpleNamespace(
        filings_total=0,
        filings_with_body=0,
        indexed_without_body=0,
        reason="  custom_label  ",
    )
    assert _gap_row_pin_reason(row) == "custom_label"


def test_gap_pin_gap_reasons_matches_library_filter_set():
    assert GAP_PIN_GAP_REASONS == frozenset(
        {"unmeasured", "zero_body", "indexed_without_body", "thin_bodies"}
    )

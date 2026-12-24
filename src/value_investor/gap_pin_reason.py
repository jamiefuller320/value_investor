"""Shared gap-pin reason labels from filing coverage counters.

Used by ``library_ingest_loop.select_library_ingest_targets`` and
``ingest_gap_closure._gap_row_pin_reason`` so eng-idle and library paths agree
on ``_gap_pin_sort_key`` sticky ranks.
"""

from __future__ import annotations

GAP_PIN_GAP_REASONS = frozenset(
    {"unmeasured", "zero_body", "indexed_without_body", "thin_bodies"}
)


def classify_gap_pin_reason(
    *,
    filings_total: int,
    filings_with_body: int,
    indexed_without_body: int = 0,
) -> str:
    """Classify a ticker row from filing counts (explicit ``.reason`` handled by callers)."""
    total = int(filings_total or 0)
    with_body = int(filings_with_body or 0)
    iwb = int(indexed_without_body or 0)
    if total == 0:
        return "unmeasured"
    if with_body == 0:
        return "zero_body"
    if iwb > 0:
        return "indexed_without_body"
    if with_body < max(3, total // 2):
        return "thin_bodies"
    return "maintain"
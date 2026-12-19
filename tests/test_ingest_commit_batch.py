"""Unit tests for ingest artifact commit batching."""

from __future__ import annotations

import time

from value_investor.ingest_commit_batch import (
    format_batch_commit_message,
    should_flush_batch,
)


def test_flush_on_name_cap():
    now = int(time.time())
    assert should_flush_batch(pending=10, last_push_epoch=now, now_epoch=now, batch_names=10)


def test_no_flush_below_name_cap_without_time():
    now = int(time.time())
    assert not should_flush_batch(
        pending=3, last_push_epoch=now, now_epoch=now + 100, batch_names=10, batch_seconds=600
    )


def test_flush_on_time_cap():
    start = 1_700_000_000
    assert should_flush_batch(
        pending=2,
        last_push_epoch=start,
        now_epoch=start + 600,
        batch_names=100,
        batch_seconds=600,
    )


def test_flush_before_deadline_margin_is_separate_from_batch():
    """Batch time is since last push, not slot deadline (shell uses DEADLINE_MARGIN)."""
    start = 1_700_000_000
    assert not should_flush_batch(
        pending=1, last_push_epoch=start, now_epoch=start + 599, batch_seconds=600
    )


def test_format_batch_message_adds_count_before_skip_ci():
    base = "chore: catalogue explorer one name [skip ci]"
    assert format_batch_commit_message(base, 1) == base
    assert (
        format_batch_commit_message(base, 12)
        == "chore: catalogue explorer one name (12 names) [skip ci]"
    )


def test_format_batch_message_without_skip_ci():
    assert format_batch_commit_message("chore: library ingest maintenance", 3) == (
        "chore: library ingest maintenance (3 names)"
    )

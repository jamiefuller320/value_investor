"""Tests for skip_stale_rank_composite slot-ranking bench challenger."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from unittest.mock import patch

from value_investor.strategy_book_rules import BENCH_COLUMNS, REVIEW_BENCH
from value_investor.strategy_book_slot_ranking_bench import (
    COLUMN,
    SEAL_RULE,
    TITLE_UNREADABLE,
    apply_bench_flags,
    challenger_order_key,
    findings_from_store,
    kept_primary_ids,
    rule_sha256,
    stale_dropped_ids,
)


def _episode(
    *,
    ticker: str,
    signal: str,
    fill: str,
    exit_s: str,
    weeks: float | None,
    composite: float | None,
) -> dict:
    return {
        "column": "primary",
        "market": "ftse350",
        "ticker": ticker,
        "episode_id": f"ftse350:{ticker}:{signal}",
        "signal_session": signal,
        "fill_session": fill,
        "exit_session": exit_s,
        "snapshot": {
            "weeks_at_signal": weeks,
            "composite_score": composite,
        },
    }


def test_challenger_order_prefers_higher_composite_same_fill_day() -> None:
    low = _episode(
        ticker="AAA.L",
        signal="2026-01-01",
        fill="2026-01-02",
        exit_s="2026-04-01",
        weeks=10,
        composite=0.2,
    )
    high = _episode(
        ticker="BBB.L",
        signal="2026-01-01",
        fill="2026-01-02",
        exit_s="2026-04-01",
        weeks=10,
        composite=0.9,
    )
    assert challenger_order_key(high) < challenger_order_key(low)


def test_stale_skip_drops_bottom_fifth_among_priors() -> None:
    episodes = [
        _episode(
            ticker=f"T{i}.L",
            signal=f"2026-01-{i + 1:02d}",
            fill=f"2026-01-{i + 2:02d}",
            exit_s="2026-06-01",
            weeks=10.0,
            composite=0.5,
        )
        for i in range(5)
    ]
    episodes.append(
        _episode(
            ticker="STALE.L",
            signal="2026-01-06",
            fill="2026-01-07",
            exit_s="2026-06-01",
            weeks=1.0,
            composite=0.5,
        )
    )
    dropped = stale_dropped_ids(episodes)
    assert dropped == {episodes[-1]["episode_id"]}


def test_slot_contention_keeps_higher_composite_not_ticker_order() -> None:
    episodes = [
        _episode(
            ticker="ZZZ.L",
            signal="2026-02-01",
            fill="2026-02-02",
            exit_s="2026-06-01",
            weeks=20.0,
            composite=0.1,
        ),
        _episode(
            ticker="AAA.L",
            signal="2026-02-01",
            fill="2026-02-02",
            exit_s="2026-06-01",
            weeks=20.0,
            composite=0.95,
        ),
    ]
    with patch("value_investor.strategy_book_slot_ranking_bench.SLOT_COUNT", 1):
        kept = kept_primary_ids(episodes)
    assert kept == {episodes[1]["episode_id"]}


def test_apply_bench_flags_sets_column_on_primary_rows() -> None:
    episodes = [
        _episode(
            ticker="AAA.L",
            signal="2026-03-01",
            fill="2026-03-02",
            exit_s="2026-06-01",
            weeks=15.0,
            composite=0.8,
        )
    ]
    apply_bench_flags(episodes)
    assert episodes[0]["bench"][COLUMN] is True


def test_refresh_error_surfaces_as_unreadable() -> None:
    rows = findings_from_store(
        {"generated_at": "2026-12-27T22:00:00+00:00", "refresh_error": "boom"}
    )
    assert len(rows) == 1
    assert rows[0]["title"] == TITLE_UNREADABLE
    assert "boom" in rows[0]["summary"]


def test_seal_matches_registration_json() -> None:
    root = Path(__file__).resolve().parents[1]
    registration = json.loads(
        (root / "docs/data/strategy_book_registration.json").read_text(encoding="utf-8")
    )
    seals = {row["column"]: row for row in registration.get("bench_seals") or []}
    assert set(seals) == set(REVIEW_BENCH)
    assert COLUMN in seals
    assert hashlib.sha256(SEAL_RULE.encode()).hexdigest() == seals[COLUMN]["rule_sha256"]
    assert rule_sha256() == seals[COLUMN]["rule_sha256"]
    review = (root / seals[COLUMN]["review_doc"]).read_text(encoding="utf-8")
    assert f"> {SEAL_RULE}" in review
    assert COLUMN in BENCH_COLUMNS

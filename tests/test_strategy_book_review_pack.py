"""Version-review pack generator (observe-only)."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from value_investor.ops_monitor import check_strategy_book_review_pack, collect_ops_findings
from value_investor.strategy_book_review_pack import (
    FINDING_DUE_TITLE,
    FINDING_REFRESHED_TITLE,
    STORE_FAILED_TITLE,
    build_review_pack,
    challenger_minus_primary_from_paired_mean,
    compute_comparison_promotion_bar,
    ops_findings_from_strategy_book_review_pack,
    refresh_strategy_book_review_pack,
    review_due_state,
)
from value_investor.strategy_book_rules import (
    BENCH_COLUMNS,
    BENCH_MIN_COUNTED,
    COLUMN_LADDER,
    COLUMN_PRIMARY,
)


def test_sign_conversion_paired_mean() -> None:
    assert challenger_minus_primary_from_paired_mean(-0.015) == pytest.approx(0.015)
    pack_mean_pp = challenger_minus_primary_from_paired_mean(-0.015)
    assert pack_mean_pp is not None and pack_mean_pp * 100 == pytest.approx(1.5)


def test_review_due_thickness_first_review() -> None:
    due, trigger = review_due_state(
        thickness_ready=True,
        completed_count=0,
        forward_anchor=date(2026, 1, 1),
        last_completed=None,
        as_of=date(2026, 6, 1),
        review_completed=False,
    )
    assert due is True
    assert trigger == "thickness_gate"

    not_due, trig2 = review_due_state(
        thickness_ready=False,
        completed_count=0,
        forward_anchor=date(2026, 1, 1),
        last_completed=None,
        as_of=date(2026, 6, 1),
        review_completed=False,
    )
    assert not_due is False
    assert trig2 is None


def test_review_due_calendar_after_first() -> None:
    due, trigger = review_due_state(
        thickness_ready=True,
        completed_count=1,
        forward_anchor=date(2025, 1, 1),
        last_completed=date(2025, 1, 1),
        as_of=date(2025, 8, 1),
        review_completed=False,
    )
    assert due is True
    assert trigger == "calendar_26_weeks"

    not_due, _ = review_due_state(
        thickness_ready=True,
        completed_count=1,
        forward_anchor=date(2025, 1, 1),
        last_completed=date(2025, 6, 1),
        as_of=date(2025, 8, 1),
        review_completed=False,
    )
    assert not_due is False


def _minimal_observe(*, thickness_ready: bool, counted: int = 0) -> dict:
    paired = {
        COLUMN_LADDER: {
            "column": COLUMN_LADDER,
            "n": 2,
            "mean_difference": -0.015,
            "median_difference": -0.01,
            "standard_error": 0.005,
            "share_primary_better": 0.2,
            "primary_capital_days_return": 0.05,
            "column_capital_days_return": 0.06,
            "capital_days_difference": 0.01,
            "capital_days_difference_sign": "column_minus_primary",
            "unlaunched_capital_share": None,
        }
    }
    bench_col = BENCH_COLUMNS[0]
    bench = {
        bench_col: {
            "counted_mature": 0,
            "mean_difference": None,
            "standard_error": None,
            "promotion_bar": {
                "met": False,
                "count_met": False,
                "difference_met": False,
                "both_halves_same_sign": False,
                "capital_days_met": False,
                "kept_capital_days": None,
                "primary_capital_days": None,
            },
        }
    }
    return {
        "boards": {
            "thickness_gate": {
                "ready": thickness_ready,
                "counted": counted,
                "mature_episodes": counted,
                "span_sessions": 63 if thickness_ready else 10,
            },
            "paired_exits": paired,
            "bench": bench,
            "capital_view": {"unlaunched_capital_share": None, "capital_days_return": None},
        }
    }


def _seed_repo(tmp: Path, *, observe: dict, reviews: dict | None = None) -> None:
    data = tmp / "docs" / "data"
    data.mkdir(parents=True)
    (tmp / "docs" / "ops").mkdir(parents=True)
    (data / "strategy_book_observe.json").write_text(json.dumps(observe), encoding="utf-8")
    reg = {
        "registration_id": "owner-strategy-book-v0",
        "signed": True,
        "signed_at": "2026-11-05T21:00:00Z",
        "forward_live": True,
        "forward_start": "2026-11-10",
    }
    (data / "strategy_book_registration.json").write_text(json.dumps(reg), encoding="utf-8")
    log = reviews or {"schema_version": 1, "completed_count": 0, "reviews": []}
    (data / "strategy_book_version_reviews.json").write_text(json.dumps(log), encoding="utf-8")


def test_build_pack_converts_paired_sign(tmp_path: Path) -> None:
    _seed_repo(tmp_path, observe=_minimal_observe(thickness_ready=False, counted=3))
    pack, _md = build_review_pack(tmp_path, now=datetime(2026, 12, 19, tzinfo=UTC))
    row = pack["comparison_columns"][0]
    assert row["mean_difference_challenger_minus_primary"]["value"] == pytest.approx(0.015)
    assert row["mean_difference_challenger_minus_primary_pct_points"]["value"] == pytest.approx(1.5)
    assert row["share_challenger_wins"]["value"] == pytest.approx(0.8)


def test_no_overwrite_hand_written_or_generated_pack(tmp_path: Path) -> None:
    observe = _minimal_observe(thickness_ready=True, counted=48)
    _seed_repo(tmp_path, observe=observe)
    hand = tmp_path / "docs/ops/strategy-book-version-review-1-pack.md"
    hand.write_text("# hand", encoding="utf-8")
    out1 = refresh_strategy_book_review_pack(repo_root=tmp_path, persist=True)
    assert out1["generated_markdown_written"] is False
    assert out1["generated_markdown_skip_reason"] == "hand_written_pack_exists"
    hand.unlink()
    gen = tmp_path / "docs/ops/strategy-book-version-review-1-pack.generated.md"
    gen.write_text("# old generated", encoding="utf-8")
    out2 = refresh_strategy_book_review_pack(repo_root=tmp_path, persist=True)
    assert out2["generated_markdown_written"] is False
    assert out2["generated_markdown_skip_reason"] == "generated_pack_exists"
    assert gen.read_text(encoding="utf-8") == "# old generated"


def test_capital_fields_none_safe(tmp_path: Path) -> None:
    observe = _minimal_observe(thickness_ready=False)
    observe["boards"]["paired_exits"][COLUMN_LADDER]["primary_capital_days_return"] = None
    observe["boards"]["paired_exits"][COLUMN_LADDER]["column_capital_days_return"] = None
    observe["boards"]["paired_exits"][COLUMN_LADDER]["capital_days_difference"] = None
    _seed_repo(tmp_path, observe=observe)
    pack, md = build_review_pack(tmp_path, now=datetime(2026, 12, 19, tzinfo=UTC))
    row = pack["comparison_columns"][0]
    assert row["primary_capital_days_return"]["value"] is None
    assert row["capital_days_difference_challenger_minus_primary"]["value"] is None
    assert "—" in md


def test_finding_emission_due_and_refreshed() -> None:
    due_payload = {
        "observe_status": "ok",
        "review": {"due": True, "completed_in_log": False, "id": "review-1", "number": 1},
        "thickness_gate": {"counted": {"value": 48}},
        "paths": {"store": "docs/data/strategy_book_review_pack.json"},
    }
    findings = ops_findings_from_strategy_book_review_pack(due_payload)
    assert len(findings) == 1
    assert findings[0]["title"] == FINDING_DUE_TITLE

    refreshed_payload = {
        "observe_status": "ok",
        "review": {"due": False, "completed_in_log": False, "trigger": None},
        "thickness_gate": {"counted": {"value": 0}},
        "paths": {"store": "docs/data/strategy_book_review_pack.json"},
    }
    findings2 = ops_findings_from_strategy_book_review_pack(refreshed_payload)
    assert findings2[0]["title"] == FINDING_REFRESHED_TITLE


def test_ops_monitor_check_wires(tmp_path: Path) -> None:
    _seed_repo(tmp_path, observe=_minimal_observe(thickness_ready=False, counted=0))
    findings = check_strategy_book_review_pack(repo_root=tmp_path, persist=True)
    assert any(f.title == FINDING_REFRESHED_TITLE for f in findings)
    store = tmp_path / "docs/data/strategy_book_review_pack.json"
    assert store.is_file()


def test_collect_ops_findings_includes_check() -> None:
    import inspect

    assert "check_strategy_book_review_pack" in inspect.getsource(collect_ops_findings)


def _pair_episodes(
    index: int,
    *,
    week: str,
    primary_floor: float,
    column_close: float,
    capital_ret: float = 0.05,
    column_capital_ret: float | None = None,
    days: int = 30,
) -> list[dict]:
    ticker = f"T{index:03d}"
    base = {
        "market": "ftse350",
        "ticker": ticker,
        "signal_session": f"2024-01-{index % 28 + 1:02d}",
        "fill_session": f"2024-01-{index % 28 + 1:02d}",
        "entry_week": week,
        "mature": True,
        "status": "closed",
        "launched": True,
        "provenance_missing": False,
        "stake": 100.0,
        "held_calendar_days": days,
        "held_sessions": days,
        "fair_cost_return": primary_floor,
        "capital_return": capital_ret,
        "exit_reason": "floor_exit",
    }
    primary = {
        **base,
        "column": COLUMN_PRIMARY,
        "decision_return_floor": primary_floor,
        "decision_return_close": primary_floor,
    }
    col_cap = column_capital_ret if column_capital_ret is not None else capital_ret + 0.01
    column = {
        **base,
        "column": COLUMN_LADDER,
        "decision_return_floor": column_close,
        "decision_return_close": column_close,
        "fair_cost_return": column_close,
        "capital_return": col_cap,
    }
    return [primary, column]


def _episodes_meeting_comparison_bar(
    *,
    column_close_delta: float = 0.03,
    second_half_delta: float | None = None,
    column_capital_bonus: float = 0.01,
    column_capital_ret: float | None = None,
) -> list[dict]:
    episodes: list[dict] = []
    weeks = [f"2024-W{w:02d}" for w in range(1, 9)]
    for index in range(BENCH_MIN_COUNTED):
        week = weeks[index // 6]
        second_delta = column_close_delta if second_half_delta is None else second_half_delta
        base_delta = column_close_delta if index < BENCH_MIN_COUNTED // 2 else second_delta
        # Entry-week SE needs variation across ISO weeks (not a constant mean every week).
        delta = base_delta + (index // 6) * 0.002
        primary_floor = 0.01
        column_close = primary_floor + delta
        episodes.extend(
            _pair_episodes(
                index,
                week=week,
                primary_floor=primary_floor,
                column_close=column_close,
                capital_ret=0.05 + column_capital_bonus,
                column_capital_ret=column_capital_ret,
            )
        )
    return episodes


def test_comparison_exit_meeting_bar_is_recommended(tmp_path: Path) -> None:
    episodes = _episodes_meeting_comparison_bar()
    bar = compute_comparison_promotion_bar(episodes, COLUMN_LADDER)
    assert bar["met"] is True
    assert bar["t_statistic"] is not None and bar["t_statistic"] > 2.5
    assert bar["counted_mature"] >= BENCH_MIN_COUNTED

    observe = _minimal_observe(thickness_ready=False)
    observe["episodes"] = episodes
    observe["boards"]["paired_exits"][COLUMN_LADDER]["mean_difference"] = -0.03
    _seed_repo(tmp_path, observe=observe)
    pack, _ = build_review_pack(tmp_path, now=datetime(2026, 12, 19, tzinfo=UTC))
    assert pack["shortlist"]["recommended"] == COLUMN_LADDER
    assert pack["shortlist"]["recommended_kind"] == "comparison_exit"


def test_comparison_capital_days_below_primary_blocks_bar() -> None:
    episodes = _episodes_meeting_comparison_bar(column_capital_ret=0.01)
    bar = compute_comparison_promotion_bar(episodes, COLUMN_LADDER)
    assert bar["met"] is False
    assert "capital_days_below_primary" in bar["fail_reasons"]


def test_comparison_mixed_halves_blocks_bar() -> None:
    episodes = _episodes_meeting_comparison_bar(second_half_delta=-0.04)
    bar = compute_comparison_promotion_bar(episodes, COLUMN_LADDER)
    assert bar["met"] is False
    assert "halves_mixed_sign" in bar["fail_reasons"]


def test_comparison_t_stat_positive_when_store_mean_negative() -> None:
    """Store primary_minus_column is negative when challenger leads; t uses challenger minus primary."""
    episodes = _episodes_meeting_comparison_bar()
    bar = compute_comparison_promotion_bar(episodes, COLUMN_LADDER)
    assert bar["mean_challenger_minus_primary"] is not None
    assert bar["mean_challenger_minus_primary"] > 0
    store_primary_minus = -bar["mean_challenger_minus_primary"]
    assert store_primary_minus < 0
    assert challenger_minus_primary_from_paired_mean(store_primary_minus) == pytest.approx(
        bar["mean_challenger_minus_primary"]
    )
    assert bar["t_statistic"] is not None and bar["t_statistic"] > 0


def test_ops_monitor_failure_on_missing_observe(tmp_path: Path) -> None:
    data = tmp_path / "docs" / "data"
    data.mkdir(parents=True)
    (data / "strategy_book_registration.json").write_text("{}", encoding="utf-8")
    (data / "strategy_book_version_reviews.json").write_text(
        '{"completed_count":0,"reviews":[]}', encoding="utf-8"
    )
    findings = check_strategy_book_review_pack(repo_root=tmp_path, persist=False)
    assert any(f.title == STORE_FAILED_TITLE for f in findings)

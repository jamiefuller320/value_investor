"""Runtime P2 ingest scheduler: leftover, wait, fill-down."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from value_investor.library_ingest_cascade import (
    HEAD_RELEASE_PHASE2,
    load_cascade_config,
)
from value_investor.library_ingest_scheduler import (
    book_move_on,
    buy_tier_cursor_filename,
    claim_leftover,
    evaluate_scheduler,
    fill_down_markets,
    leftover_seconds,
    load_buy_tier_cursor,
    next_open_name,
    persist_head_runtime_from_loop,
    plan_slot_rotation,
    record_buy_tier_cursor,
    record_head_run,
    resume_name_order,
    seated_book_ids,
    seated_walk_continues_to_buy_tier,
    walk_catalogue_buy_tier,
    walk_slot_books,
)

POLICY = {
    "focus_market": "euro_depth",
    "market_queue": ["sp500", "asx200", "ftse_smallcap"],
    "ingest_parallel_sprint": ["sp500"],
    "ingest_parallel_sprint_2": ["asx200"],
    "ingest_effort_cascade": {"enabled": True, "scheduler_enabled": True},
}
AFTERNOON = datetime(2026, 9, 4, 14, 15, tzinfo=UTC)
PEAK = datetime(2026, 9, 4, 8, 15, tzinfo=UTC)


def _head_state(
    *,
    leftover: float,
    finished_at: datetime,
    allocations: list[dict] | None = None,
) -> dict:
    return {
        "schema_version": 1,
        "head_run": {
            "finished_at": finished_at.isoformat(),
            "leftover_seconds": leftover,
        },
        "allocations": allocations or [],
    }


def test_leftover_seconds_fresh_unclaimed():
    cfg = load_cascade_config(POLICY)
    state = _head_state(leftover=900.0, finished_at=AFTERNOON)
    assert leftover_seconds(state, config=cfg, now=AFTERNOON + timedelta(minutes=10)) == 900.0


def test_leftover_seconds_stale_after_max_age():
    cfg = load_cascade_config(POLICY)
    state = _head_state(leftover=900.0, finished_at=AFTERNOON)
    later = AFTERNOON + timedelta(hours=5)
    assert leftover_seconds(state, config=cfg, now=later) == 0.0


def test_leftover_seconds_subtracts_claims():
    cfg = load_cascade_config(POLICY)
    state = _head_state(
        leftover=900.0,
        finished_at=AFTERNOON,
        allocations=[{"stream": 1, "granted_seconds": 400.0}],
    )
    assert leftover_seconds(state, config=cfg, now=AFTERNOON) == 500.0


def test_fill_down_keeps_assigned_when_it_needs_work():
    assert fill_down_markets(1, policy=POLICY, needing=["sp500", "ftse_smallcap"]) == ["sp500"]
    assert fill_down_markets(2, policy=POLICY, needing=["asx200", "ftse_smallcap"]) == ["asx200"]


def test_fill_down_skips_other_stream_assigned_markets():
    assert fill_down_markets(1, policy=POLICY, needing=["asx200", "ftse_smallcap"]) == [
        "ftse_smallcap"
    ]
    assert fill_down_markets(2, policy=POLICY, needing=["sp500", "ftse_smallcap"]) == [
        "ftse_smallcap"
    ]


def test_evaluate_scheduler_waits_then_skips_after_wait():
    waiting = evaluate_scheduler(
        1,
        policy=POLICY,
        head_at_parity=False,
        needing_markets=["sp500"],
        head_in_progress=True,
        now=AFTERNOON,
    )
    assert waiting.action == "wait"
    assert waiting.code == "wait_predecessor"
    assert waiting.wait_seconds == 2400.0

    skipped = evaluate_scheduler(
        1,
        policy=POLICY,
        head_at_parity=False,
        needing_markets=["sp500"],
        head_in_progress=True,
        waited_seconds=2400.0,
        now=AFTERNOON,
    )
    assert skipped.action == "skip"
    assert skipped.code == "yield_after_wait"


def test_evaluate_scheduler_small_leftover_does_not_shrink_spare():
    state = _head_state(leftover=200.0, finished_at=AFTERNOON)
    decision = evaluate_scheduler(
        1,
        policy=POLICY,
        head_at_parity=False,
        needing_markets=["sp500"],
        leftover_state=state,
        head_in_progress=False,
        now=AFTERNOON,
    )
    assert decision.action == "run"
    assert decision.code == "dynamic_width"
    assert decision.budget_mode == "spare"
    assert decision.max_runtime_seconds == 2100.0
    assert decision.leftover_granted == 0.0


def test_evaluate_scheduler_large_leftover_boosts_spare():
    state = _head_state(leftover=1700.0, finished_at=AFTERNOON)
    decision = evaluate_scheduler(
        1,
        policy=POLICY,
        head_at_parity=False,
        needing_markets=["sp500"],
        leftover_state=state,
        head_in_progress=False,
        now=AFTERNOON,
        unfilled_names=2,
        head_unfilled_names=0,
    )
    assert decision.action == "run"
    assert decision.code == "leftover"
    assert decision.budget_mode == "leftover"
    assert decision.max_runtime_seconds == 1700.0
    assert decision.leftover_granted == 1700.0
    assert decision.max_targets == 10


def test_evaluate_scheduler_peak_hour_fallback_only_when_head_unknown():
    unknown = evaluate_scheduler(
        2,
        policy=POLICY,
        head_at_parity=False,
        needing_markets=["asx200"],
        head_in_progress=None,
        now=PEAK,
    )
    assert unknown.action == "skip"
    assert unknown.code == "peak_hour_fallback"

    idle = evaluate_scheduler(
        2,
        policy=POLICY,
        head_at_parity=False,
        needing_markets=["asx200"],
        head_in_progress=False,
        now=PEAK,
    )
    assert idle.action == "run"
    assert idle.code == "dynamic_width"
    assert idle.max_runtime_seconds == 2100.0


def test_evaluate_scheduler_phase2_release():
    policy = {
        **POLICY,
        "ingest_effort_cascade": {
            "enabled": True,
            "scheduler_enabled": True,
            "head_release_when": HEAD_RELEASE_PHASE2,
        },
    }
    still_fat = evaluate_scheduler(
        1,
        policy=policy,
        head_at_parity=False,
        phase2_ready=False,
        needing_markets=["sp500"],
        head_in_progress=False,
        now=AFTERNOON,
    )
    assert still_fat.budget_mode == "spare"
    released = evaluate_scheduler(
        1,
        policy=policy,
        head_at_parity=False,
        phase2_ready=True,
        needing_markets=["sp500"],
        head_in_progress=False,
        now=AFTERNOON,
    )
    assert released.action == "run"
    assert released.code == "head_released"
    assert released.budget_mode == "full"
    assert released.max_runtime_seconds == 4200.0


def test_evaluate_scheduler_disabled_uses_dynamic_width_not_fractions():
    policy = {
        **POLICY,
        "ingest_effort_cascade": {"enabled": True, "scheduler_enabled": False},
    }
    decision = evaluate_scheduler(
        1,
        policy=policy,
        head_at_parity=False,
        needing_markets=["sp500"],
        leftover_state=_head_state(leftover=1700.0, finished_at=AFTERNOON),
        head_in_progress=False,
        now=AFTERNOON,
    )
    assert decision.code == "dynamic_width"
    assert decision.max_runtime_seconds == 2100.0
    assert decision.leftover_granted == 0.0


def test_claim_leftover_and_persist_head_runtime(tmp_path: Path):
    path = tmp_path / "ingest_cascade_runtime.json"
    state = record_head_run(
        used_seconds=400.0,
        budget_seconds=2100.0,
        runtime_cutoff=False,
        head_market="euro_depth",
        head_at_parity=False,
        now=AFTERNOON,
        path=path,
    )
    assert state["head_run"]["leftover_seconds"] == 1700.0
    cfg = load_cascade_config(POLICY)
    claim_leftover(state, stream=1, granted_seconds=1700.0, now=AFTERNOON, path=path)
    assert leftover_seconds(state, config=cfg, now=AFTERNOON) == 0.0

    cutoff = record_head_run(
        used_seconds=2100.0,
        budget_seconds=2100.0,
        runtime_cutoff=True,
        head_market="euro_depth",
        head_at_parity=False,
        now=AFTERNOON,
        path=path,
    )
    assert cutoff["head_run"]["leftover_seconds"] == 0.0

    written = persist_head_runtime_from_loop(
        market_id="euro_depth",
        used_seconds=500.0,
        budget_seconds=2100.0,
        runtime_cutoff=False,
        head_at_parity=False,
        policy=POLICY,
        library_root=tmp_path,
        now=AFTERNOON,
    )
    assert written is not None
    assert written["head_run"]["leftover_seconds"] == 1600.0
    assert (
        persist_head_runtime_from_loop(
            market_id="sp500",
            used_seconds=100.0,
            budget_seconds=1050.0,
            runtime_cutoff=False,
            head_at_parity=False,
            policy=POLICY,
            library_root=tmp_path,
            now=AFTERNOON,
        )
        is None
    )


def test_dispatch_attaches_fill_down_scheduler_markets():
    from unittest.mock import patch

    from value_investor.library_ingest_dispatch import _scheduler_stream_markets

    evaluation = {
        "parallel_sprint_status": [{"market_id": "sp500", "should_run_parallel_ingest": False}],
        "parallel_sprint_2_status": [{"market_id": "asx200", "should_run_parallel_ingest": False}],
    }
    gaps = {
        "unmeasured_buy_tier": 2,
        "zero_body_buy_tier": 0,
        "thin_body_buy_tier": 1,
        "indexed_without_body": 4,
    }
    parity = {
        "unmeasured_buy_tier": 0,
        "zero_body_buy_tier": 0,
        "thin_body_buy_tier": 0,
        "indexed_without_body": 0,
    }

    def _health(market_id: str, **_kwargs):
        return gaps if market_id == "ftse_smallcap" else parity

    with patch(
        "value_investor.library_ingest_dispatch.snapshot_library_buy_tier_filing_health",
        side_effect=_health,
    ):
        attached = _scheduler_stream_markets(evaluation, policy=POLICY, library_root=Path("."))
    assert attached["scheduler_stream_1_markets"] == ["ftse_smallcap"]
    assert attached["scheduler_stream_2_markets"] == ["ftse_smallcap"]


def test_rotation_gives_the_head_first_claim_then_walks_the_others():
    order = plan_slot_rotation(
        ["asx200", "euro_depth", "sp500", "sti"],
        head="euro_depth",
        head_needs_fat_slot=True,
        last_completed="sp500",
    )
    assert order == ["euro_depth", "sti", "asx200", "sp500"]


def test_released_head_does_not_take_the_first_claim():
    order = plan_slot_rotation(
        ["euro_depth", "sp500", "sti"],
        head="euro_depth",
        head_needs_fat_slot=False,
        last_completed="euro_depth",
    )
    assert order == ["sp500", "sti", "euro_depth"]


def test_seated_books_skip_unseated_queue_names():
    policy = {
        "focus_market": "euro_depth",
        "ingest_parallel_sprint": [],
        "ingest_parallel_sprint_2": ["sti"],
        "market_queue": ["sp400", "sp500"],
        "ingest_exhausted_markets": ["sp500", "asx200"],
        "ingest_parity_markets": ["euro_depth"],
        "ladder": {"admitted_learning_markets": ["sp500"]},
    }
    seated = seated_book_ids(policy)
    assert seated == ["euro_depth", "sti", "sp500", "asx200"]
    assert "sp400" not in seated


def test_book_move_on_list_done_nothing_improves_and_cutoff():
    assert book_move_on(targets=0, improved=0, runtime_cutoff=False) == "list_done"
    assert book_move_on(targets=1, improved=0, runtime_cutoff=False) == "nothing_improves"
    assert book_move_on(targets=1, improved=0, runtime_cutoff=True) is None
    assert (
        book_move_on(targets=3, improved=2, runtime_cutoff=False, requested_targets=24)
        == "list_done"
    )
    assert book_move_on(targets=24, improved=4, runtime_cutoff=False, requested_targets=24) is None


def test_walk_moves_on_when_the_list_is_short_or_nothing_improves():
    def run_book(market: str, seconds_left: float) -> dict:
        del seconds_left
        if market == "euro_depth":
            return {"targets": 3, "improved": 2, "runtime_cutoff": False, "seconds": 145}
        if market == "sp500":
            return {"targets": 1, "improved": 0, "runtime_cutoff": True, "seconds": 7}
        raise AssertionError(market)

    payload = walk_slot_books(
        ["euro_depth", "sp500", "sti"],
        run_book=run_book,
        budget_seconds=2700,
        requested_targets=24,
    )
    assert [row["market"] for row in payload["visits"]] == ["euro_depth", "sp500"]
    assert payload["reason"] == "runtime_cutoff"
    assert payload["moved_on"] == [{"market": "euro_depth", "reason": "list_done"}]


def test_walk_stays_on_a_book_that_fills_the_batch():
    calls = {"euro": 0}

    def run_book(market: str, seconds_left: float) -> dict:
        del seconds_left
        if market == "euro_depth":
            calls["euro"] += 1
            if calls["euro"] == 1:
                return {"targets": 24, "improved": 4, "runtime_cutoff": False, "seconds": 100}
            return {"targets": 2, "improved": 1, "runtime_cutoff": False, "seconds": 20}
        return {"targets": 1, "improved": 0, "runtime_cutoff": False, "seconds": 5}

    payload = walk_slot_books(
        ["euro_depth", "sp500"],
        run_book=run_book,
        budget_seconds=2700,
        requested_targets=24,
    )
    assert [row["market"] for row in payload["visits"]] == ["euro_depth", "euro_depth", "sp500"]
    assert payload["moved_on"] == [
        {"market": "euro_depth", "reason": "list_done"},
        {"market": "sp500", "reason": "nothing_improves"},
    ]
    assert payload["reason"] == "rotation_done"


def test_buy_tier_starts_only_after_the_seated_walk_finishes():
    assert seated_walk_continues_to_buy_tier("rotation_done") is True
    assert seated_walk_continues_to_buy_tier("runtime_cutoff") is False
    assert seated_walk_continues_to_buy_tier("budget_spent") is False


def test_buy_tier_moves_on_at_parity_or_when_nothing_improves():
    calls = {"AAA": 0}

    def run_name(ticker: str, seconds_left: float) -> dict:
        del seconds_left
        if ticker == "AAA_US_EQ":
            calls["AAA"] += 1
            if calls["AAA"] == 1:
                return {
                    "targets": 1,
                    "improved": 1,
                    "filing_parity": False,
                    "runtime_cutoff": False,
                    "seconds": 30,
                }
            return {
                "targets": 1,
                "improved": 1,
                "filing_parity": True,
                "runtime_cutoff": False,
                "seconds": 20,
            }
        if ticker == "BBB_US_EQ":
            return {
                "targets": 1,
                "improved": 0,
                "filing_parity": False,
                "runtime_cutoff": False,
                "seconds": 15,
            }
        return {
            "targets": 1,
            "improved": 1,
            "filing_parity": False,
            "runtime_cutoff": True,
            "seconds": 40,
        }

    payload = walk_catalogue_buy_tier(
        ["AAA_US_EQ", "BBB_US_EQ", "CCC_US_EQ"],
        run_name=run_name,
        budget_seconds=2700,
    )
    assert [row["name"] for row in payload["visits"]] == [
        "AAA_US_EQ",
        "AAA_US_EQ",
        "BBB_US_EQ",
        "CCC_US_EQ",
    ]
    assert payload["reason"] == "runtime_cutoff"
    assert payload["book"] == "catalogue_buy_tier"
    assert payload["moved_on"] == [
        {"name": "AAA_US_EQ", "reason": "list_done"},
        {"name": "BBB_US_EQ", "reason": "nothing_improves"},
    ]
    assert all("market" not in row for row in payload["visits"])


def test_resume_name_order_starts_at_the_saved_name_and_does_not_wrap():
    names = ["04Qd_EQ", "096d_EQ", "AAAd_EQ"]
    assert resume_name_order(names, None) == names
    assert resume_name_order(names, "096d_EQ") == ["096d_EQ", "AAAd_EQ"]
    assert resume_name_order(names, "ZZZZ") == names
    assert resume_name_order(names, "1Q5d_EQ") == ["AAAd_EQ"]
    assert next_open_name(names, "04Qd_EQ") == "096d_EQ"
    assert next_open_name(names, "AAAd_EQ") is None


def test_buy_tier_cursor_round_trip(tmp_path: Path):
    saved = record_buy_tier_cursor(tmp_path, "096d_EQ", reason="nothing_improves")
    assert saved["resume"] == "096d_EQ"
    assert saved["reason"] == "nothing_improves"
    assert load_buy_tier_cursor(tmp_path)["resume"] == "096d_EQ"
    cleared = record_buy_tier_cursor(tmp_path, None, reason="buy_tier_done")
    assert cleared["resume"] is None


def test_each_slot_keeps_its_own_buy_tier_cursor(tmp_path: Path):
    record_buy_tier_cursor(tmp_path, "HE8d_EQ", reason="nothing_improves")
    assert load_buy_tier_cursor(tmp_path, slot="sprint")["resume"] == "HE8d_EQ"
    assert load_buy_tier_cursor(tmp_path, slot="maintenance")["resume"] == "HE8d_EQ"
    record_buy_tier_cursor(tmp_path, "HF1d_EQ", reason="nothing_improves", slot="sprint")
    record_buy_tier_cursor(tmp_path, "AAA_US_EQ", reason="runtime_cutoff", slot="maintenance")
    assert load_buy_tier_cursor(tmp_path, slot="sprint")["resume"] == "HF1d_EQ"
    assert load_buy_tier_cursor(tmp_path, slot="maintenance")["resume"] == "AAA_US_EQ"
    record_buy_tier_cursor(tmp_path, "S2_EQ", reason="nothing_improves", slot="sprint_2")
    record_buy_tier_cursor(tmp_path, "HEAD_EQ", reason="list_done", slot="head")
    assert load_buy_tier_cursor(tmp_path, slot="sprint_2")["resume"] == "S2_EQ"
    assert load_buy_tier_cursor(tmp_path, slot="head")["resume"] == "HEAD_EQ"
    assert load_buy_tier_cursor(tmp_path, slot="sprint")["resume"] == "HF1d_EQ"
    assert load_buy_tier_cursor(tmp_path)["resume"] == "HE8d_EQ"
    assert buy_tier_cursor_filename("sprint") == "catalogue_buy_tier_cursor_sprint.json"
    assert buy_tier_cursor_filename("maintenance") != buy_tier_cursor_filename("sprint")
    assert (tmp_path / "catalogue_buy_tier_cursor_sprint.json").is_file()
    assert (tmp_path / "catalogue_buy_tier_cursor_maintenance.json").is_file()

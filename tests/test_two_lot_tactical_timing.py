"""L569 tactical timing overlays on the two-lot replay."""

from value_investor.two_lot_tactical_timing import (
    EDGE_MIN,
    FINDING_TITLE,
    LEARNING_QUESTION,
    extract_tactical_episodes,
    ops_finding_from_tactical_timing,
    score_episode_overlays,
)


def _pass(day: int, price: float, *, in_set: bool = True, timing: str = "neutral") -> dict:
    row = {
        "ticker": "AAA.L",
        "price": price,
        "signal": "buy" if in_set else "hold",
        "timing_signal": timing,
        "trade_plan": {
            "tactical_stop_loss": 85.0,
            "tactical_take_profit": 115.0,
        },
    }
    return {
        "acted": True,
        "logged_at": f"2026-09-{day:02d}T09:00:00+00:00",
        "nav_before": 1000.0,
        "nav_after": 1000.0,
        "max_positions": 5,
        "candidates": [row],
        "selection": {
            "skip_timing_wait": True,
            "exit_confirm_screens": 2,
            "reentry_cooldown_screens": 1,
            "min_rebalance_notional_gbp": 0.0,
        },
    }


def test_extracts_closed_tactical_episode_on_target():
    passes = [
        _pass(1, 100.0),
        _pass(2, 120.0),
    ]
    closed = extract_tactical_episodes(
        passes,
        buy_cost=0.0,
        sell_cost=0.0,
        exit_confirm=2,
        reentry_cooldown=1,
        min_notional=0.0,
        max_positions=5,
        starting_cash=1000.0,
    )
    assert len(closed) == 1
    assert closed[0]["exit_reason"] == "target"
    score_episode_overlays(closed[0], passes, external_price=None)
    base = closed[0]["overlays"]["replay_baseline"]
    assert base["scored"] is True


def test_learning_question_is_pinned():
    assert "tactical sleeve only" in LEARNING_QUESTION.lower()


def test_ops_finding_fires_when_overlay_beats_baseline():
    payload = {
        "track_id": "buy_tier_level",
        "tactical_timing": {
            "status": "ok",
            "closed_episodes": 8,
            "median_fair_cost_episode_pct": {
                "replay_baseline": 0.02,
                "dca_2x_weekly": 0.04,
            },
            "best_overlay_vs_baseline": {
                "overlay": "dca_2x_weekly",
                "median_delta_pp": EDGE_MIN + 0.005,
            },
        },
    }
    finding = ops_finding_from_tactical_timing(payload)
    assert finding is not None
    assert finding["title"] == FINDING_TITLE

"""Score lab: can a signal score rank strategy-book trades, and how finely (exploratory)."""

from __future__ import annotations

import random
from datetime import date, timedelta

import pytest

from value_investor import strategy_book_score_lab as score_lab

WINDOWS = {
    "development": ("2000-01-01", "2012-12-31"),
    "confirmation": ("2013-01-01", "2025-09-30"),
}


def _book(seed: int, *, planted: bool) -> list[dict]:
    rng = random.Random(seed)
    base = date(2000, 1, 3)
    rows = []
    for n in range(4000):
        day = rng.randrange(0, 9300)
        lo252 = rng.random()
        noise = rng.random()
        ret = (0.10 * (lo252 - 0.5) if planted else 0.0) + rng.gauss(0.0, 0.03)
        iso = lambda k: (base + timedelta(days=k)).isoformat()  # noqa: E731
        rows.append(
            {
                "market": "sp500",
                "ticker": f"T{n:04d}",
                "signal_session": iso(day),
                "fill_session": iso(day + 1),
                "exit_session": iso(day + 1 + rng.randrange(20, 90)),
                "entry_week": iso(day - day % 7),
                "fair_cost_return": ret,
                "decision_return_floor": ret,
                "matched_excess": ret,
                "mature": True,
                "snapshot": {"composite_score": noise, "close_vs_sma200": lo252},
                "channels": {"lo252_dist_pct": lo252, "sma200_dist_pct": lo252, "ch126_z": noise},
            }
        )
    return rows


def test_scores_and_features_are_fixed():
    assert score_lab.SCORES == ("price_position", "fitted_top5", "fitted_top10", "composite_score")
    assert set(score_lab.PRICE_POSITION) <= set(score_lab.FEATURES)
    assert "signal_rank" not in score_lab.FEATURES
    assert score_lab.DECILES == 10


def test_spearman_matches_known_orders():
    assert score_lab.spearman([1, 2, 3, 4], [10, 20, 30, 40]) == pytest.approx(1.0)
    assert score_lab.spearman([1, 2, 3, 4], [4, 3, 2, 1]) == pytest.approx(-1.0)
    assert score_lab.spearman([1, 1, 1], [1, 2, 3]) is None


def test_percentiles_read_only_earlier_sessions(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(score_lab, "WARMUP_SIGNALS", 2)
    rows = [
        {"market": "m", "ticker": t, "signal_session": s, "channels": {"lo252_dist_pct": v}}
        for t, s, v in (
            ("A", "2001-01-01", 1.0),
            ("B", "2001-01-02", 3.0),
            ("C", "2001-01-03", 2.0),
            ("D", "2001-01-03", 9.0),
        )
    ]
    pct = score_lab.percentiles(rows)
    assert pct[("m", "A", "2001-01-01")] == {}
    assert pct[("m", "C", "2001-01-03")]["lo252_dist_pct"] == pytest.approx(0.5)
    assert pct[("m", "D", "2001-01-03")]["lo252_dist_pct"] == pytest.approx(1.0)


def test_a_planted_signal_is_found_ranked_and_picked():
    result = score_lab.lab_boards(_book(1, planted=True), WINDOWS)
    top = result["weights"]["fitted_top5"][0]
    assert top["feature"] in {"lo252_dist_pct", "sma200_dist_pct", "close_vs_sma200"}
    assert top["sign"] == 1
    check = result["boards"]["check"]["scores"]["price_position"]
    assert check["rank_correlation"] > 0.3
    assert check["top_minus_bottom_decile"] > check["top_minus_bottom_fifth"] > 0
    assert len(check["deciles"]) == 10
    assert check["slot_book_ranked_vs_random"] > 0
    noise = result["boards"]["check"]["scores"]["composite_score"]
    assert abs(noise["rank_correlation"]) < 0.1
    choice = score_lab.apply_choice_rule(result["boards"])
    assert choice["pick"] in {"price_position", "fitted_top5", "fitted_top10"}
    assert "composite_score" in choice["failed"]


def test_no_signal_means_no_pick():
    result = score_lab.lab_boards(_book(2, planted=False), WINDOWS)
    choice = score_lab.apply_choice_rule(result["boards"])
    assert set(result["boards"]) == {
        "fit",
        "check",
        "development_whole",
        "confirmation_whole",
        "confirmation_first_half",
        "confirmation_second_half",
    }
    assert choice["pick"] is None or choice["pick"] in score_lab.SCORES
    assert len(choice["failed"]) >= 3

"""Score lab: a screen that reliably finds quick market-beating trades (exploratory)."""

from __future__ import annotations

import json
import random
from datetime import date, timedelta
from pathlib import Path

import pytest
from _lab_privacy_risk import assert_word_ticker_safe
from test_strategy_book_us_rehearsal import NAMES, licensed, make_repo  # noqa: F401

from value_investor import strategy_book_score_lab as score_lab
from value_investor import strategy_book_us_rehearsal as rehearsal

WINDOWS = {
    "development": ("2000-01-01", "2012-12-31"),
    "confirmation": ("2013-01-01", "2025-09-30"),
}


def _book(seed: int, *, planted: bool, size: int = 4000) -> list[dict]:
    """Synthetic episodes; when planted, a high lo252 means more excess and a shorter hold."""
    rng = random.Random(seed)
    base = date(2000, 1, 3)
    rows = []
    for n in range(size):
        day = rng.randrange(0, 9300)
        lo252 = rng.random()
        noise = rng.random()
        if planted:
            excess = 0.04 * (lo252 - 0.5) + rng.gauss(0.0, 0.03)
            hold = 15 + int(70 * (1.0 - lo252)) + rng.randrange(0, 10)
        else:
            excess = rng.gauss(0.0, 0.03)
            hold = rng.randrange(20, 90)
        iso = lambda k: (base + timedelta(days=k)).isoformat()  # noqa: E731
        rows.append(
            {
                "market": "sp500",
                "ticker": f"T{n:04d}",
                "signal_session": iso(day),
                "fill_session": iso(day + 1),
                "exit_session": iso(day + 1 + hold),
                "entry_week": iso(day - day % 7),
                "fair_cost_return": excess + 0.005,
                "decision_return_floor": excess + 0.005,
                "matched_excess": excess,
                "mature": True,
                "snapshot": {"composite_score": noise, "close_vs_sma200": lo252},
                "channels": {"lo252_dist_pct": lo252, "sma200_dist_pct": lo252, "ch126_z": noise},
            }
        )
    return rows


def test_scores_target_and_constants_are_fixed():
    assert score_lab.SCORES == (
        "price_position",
        "fitted_top5",
        "fitted_top10",
        "screen_composite",
    )
    assert set(score_lab.PRICE_POSITION) <= set(score_lab.FEATURES)
    assert "signal_rank" not in score_lab.FEATURES
    assert score_lab.DECILES == 10
    assert score_lab.OUTCOME == "excess_per_year"
    assert score_lab.SECONDARY_OUTCOMES == ("matched_excess", "decision_return_floor")
    assert score_lab.MIN_DAYS_HELD == 5 and score_lab.DAYS_PER_YEAR == 365.0
    assert score_lab.SCREEN_CUTS == {"top_half": 0.5, "top_fifth": 0.8}
    assert score_lab.CHOICE_SCREEN == "top_fifth"


def test_outcome_is_excess_per_capital_year_with_a_days_floor():
    row = {"fill_session": "2001-01-01", "exit_session": "2001-07-02", "matched_excess": 0.05}
    out = score_lab.with_outcomes(row)
    assert out["days_held"] == 182
    assert out["excess_per_year"] == pytest.approx(0.05 / (182 / 365))
    quick = score_lab.with_outcomes({**row, "exit_session": "2001-01-02"})
    assert quick["days_held"] == score_lab.MIN_DAYS_HELD
    assert quick["excess_per_year"] == pytest.approx(0.05 * 365 / 5)
    assert score_lab.with_outcomes({**row, "matched_excess": None})["excess_per_year"] is None
    assert "excess_per_year" not in row


def test_trade_stats_report_reliability_and_turnover():
    rows = [
        score_lab.with_outcomes(
            {
                "fill_session": "2001-01-01",
                "exit_session": exit_,
                "matched_excess": excess,
                "decision_return_floor": excess,
            }
        )
        for exit_, excess in (("2001-01-31", 0.03), ("2001-03-02", -0.01), ("2001-04-01", 0.02))
    ]
    stats = score_lab.trade_stats(rows)
    assert stats["count"] == 3
    assert stats["hit_rate"] == pytest.approx(2 / 3)
    assert stats["days_held_median"] == 60
    assert stats["capital_days_excess"] == pytest.approx(0.04 / (180 / 365))
    assert stats["matched_excess_mean"] == pytest.approx(0.04 / 3)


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

    scores = {"s": {score_lab.ranking._key(r): r["channels"]["lo252_dist_pct"] for r in rows}}
    screen = score_lab.score_percentiles(rows, scores)
    assert screen[("m", "B", "2001-01-02")] == {}
    assert screen[("m", "D", "2001-01-03")]["s"] == pytest.approx(1.0)


def test_a_planted_signal_is_found_screened_and_picked():
    result = score_lab.lab_boards(_book(1, planted=True), WINDOWS)
    top = result["weights"]["fitted_top5"][0]
    assert top["feature"] in {"lo252_dist_pct", "sma200_dist_pct", "close_vs_sma200"}
    assert top["sign"] == 1
    board = result["boards"]["check"]
    check = board["scores"]["price_position"]
    assert check["rank_correlation"] > 0.3
    assert check["rank_correlation_matched_excess"] > 0
    assert check["top_minus_bottom_decile"] > check["top_minus_bottom_fifth"] > 0
    assert len(check["deciles"]) == 10
    assert check["fifths"][-1]["days_held_median"] < check["fifths"][0]["days_held_median"]
    assert check["fifths"][-1]["hit_rate"] > check["fifths"][0]["hit_rate"]
    top_fifth = check["screens"]["top_fifth"]
    assert 0.1 < top_fifth["kept_share"] < 0.3
    assert top_fifth["capital_days_excess_gain"] > 0 and top_fifth["hit_rate_gain"] > 0
    assert (
        top_fifth["kept"]["capital_days_excess"]
        > check["screens"]["top_half"]["kept"]["capital_days_excess"]
        > board["all_signals"]["capital_days_excess"]
    )
    noise = board["scores"]["screen_composite"]
    assert abs(noise["rank_correlation"]) < 0.1
    choice = score_lab.apply_choice_rule(result["boards"])
    assert choice["pick"] in {"price_position", "fitted_top5", "fitted_top10"}
    assert "screen_composite" in choice["failed"]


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


def _choice_boards(gains: dict[str, tuple[float, float, float]]) -> dict:
    """Check rho, check hit gain, and the screen's capital-days gain (same in every section)."""

    def section() -> dict:
        return {
            "scores": {
                name: {
                    "rank_correlation": rho,
                    "screens": {
                        "top_fifth": {"capital_days_excess_gain": cde, "hit_rate_gain": hit}
                    },
                }
                for name, (rho, hit, cde) in gains.items()
            }
        }

    return {
        label: section()
        for label in ("check", "confirmation_first_half", "confirmation_second_half")
    }


def test_choice_rule_needs_check_reliability_and_both_confirmation_halves():
    boards = _choice_boards(
        {
            "price_position": (0.05, 0.02, 0.10),
            "fitted_top5": (0.08, 0.03, 0.20),
            "fitted_top10": (0.06, -0.01, 0.30),
            "screen_composite": (-0.01, 0.01, 0.05),
        }
    )
    choice = score_lab.apply_choice_rule(boards)
    assert choice["eligible"] == ["fitted_top5", "price_position"]
    assert choice["pick"] == "fitted_top5"
    assert choice["failed"]["fitted_top10"] == ["screen_hit_rate_not_above_all_check"]
    assert "rank_correlation_not_positive_check" in choice["failed"]["screen_composite"]

    boards = json.loads(json.dumps(boards))
    half = boards["confirmation_second_half"]["scores"]["fitted_top5"]["screens"]["top_fifth"]
    half["capital_days_excess_gain"] = None
    choice = score_lab.apply_choice_rule(boards)
    assert choice["pick"] == "price_position"
    assert choice["failed"]["fitted_top5"] == [
        "screen_capital_days_excess_not_above_all_confirmation_second_half"
    ]


def test_score_lab_needs_the_reveal_and_commits_aggregates_only(
    licensed: dict[str, Path],  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(score_lab, "WARMUP_SIGNALS", 3)
    monkeypatch.setattr(score_lab, "FIT_MIN_PRESENT", 3)
    repo = make_repo(tmp_path / "repo")
    paths = (licensed["build"], licensed["mid"], licensed["sharadar"])
    with pytest.raises(rehearsal.RehearsalRefused, match="development"):
        rehearsal.score_lab(*paths, repo_root=repo)
    rehearsal.develop(*paths, repo_root=repo)
    with pytest.raises(rehearsal.RehearsalRefused, match="not revealed"):
        rehearsal.score_lab(*paths, repo_root=repo)
    rehearsal.reveal(*paths, repo_root=repo)
    before = (repo / rehearsal.STORE_PATH).read_bytes()

    payload = rehearsal.score_lab(*paths, repo_root=repo)["store"]
    text = (repo / rehearsal.SCORE_LAB_PATH).read_text()
    assert (repo / rehearsal.STORE_PATH).read_bytes() == before
    assert payload["exploratory"] is True and payload["evidence"] is False
    assert payload["influences_live"] is False
    assert "owner, 2026-11-30" in payload["purpose"]
    assert payload["windows_reproduced"] == {"development": True, "confirmation": True}
    assert payload["rule"]["outcome"] == "excess_per_year"
    assert payload["rule"]["min_days_held"] == score_lab.MIN_DAYS_HELD
    assert payload["rule"]["screen_cuts"] == score_lab.SCREEN_CUTS
    assert set(payload["weights"]) == {"fitted_top5", "fitted_top10"}
    assert set(payload["boards"]) == {
        "fit",
        "check",
        "development_whole",
        "confirmation_whole",
        "confirmation_first_half",
        "confirmation_second_half",
    }
    for board in payload["boards"].values():
        assert set(board["scores"]) == set(score_lab.SCORES)
        for row in board["scores"].values():
            assert set(row["screens"]) == set(score_lab.SCREEN_CUTS)
    for ticker in NAMES:
        assert ticker not in text
    assert rehearsal.privacy_violations(payload, NAMES) == []
    assert_word_ticker_safe(payload)
    assert set(payload["choice"]) == {"eligible", "pick", "failed"}
    table = rehearsal.score_lab_table(payload)
    assert len(table) == len(payload["boards"]) * len(score_lab.SCORES)
    assert rehearsal.TITLE_SCORE_LAB in {row["title"] for row in rehearsal.findings(repo)}

    store = json.loads(before)
    store["licensed_data"]["deleted_at"] = "2026-12-01T00:00:00+00:00"
    (repo / rehearsal.STORE_PATH).write_text(json.dumps(store))
    with pytest.raises(rehearsal.RehearsalRefused, match="deleted"):
        rehearsal.score_lab(*paths, repo_root=repo)


def test_cli_lists_the_score_lab():
    with pytest.raises(SystemExit):
        rehearsal.main(["score-lab", "--help"])

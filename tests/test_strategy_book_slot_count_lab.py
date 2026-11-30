"""Slot-count lab: how many slots the strategy book should hold (exploratory)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from _lab_privacy_risk import assert_word_ticker_safe
from test_strategy_book_ranking_lab import _crowded_book
from test_strategy_book_us_rehearsal import NAMES, licensed, make_repo  # noqa: F401

from value_investor import strategy_book_ranking_lab as ranking
from value_investor import strategy_book_slot_count_lab as slot_lab
from value_investor import strategy_book_us_rehearsal as rehearsal
from value_investor.strategy_book_rules import SLOT_COUNT


def test_counts_are_fixed_and_start_at_the_registered_book():
    assert slot_lab.SLOT_COUNTS[0] == SLOT_COUNT == 20
    assert list(slot_lab.SLOT_COUNTS) == sorted(set(slot_lab.SLOT_COUNTS))
    assert slot_lab.RETURN_TOLERANCE == 0.005 and slot_lab.SPREAD_SHARE == 0.5
    for column in slot_lab.CONTEXT_RULES:
        assert column in {rule.column for rule in ranking.RANK_RULES}


def test_default_simulation_is_unchanged_and_a_wider_book_skips_less():
    rows = _crowded_book()
    registered = ranking.simulate(rows, ranking.registered_order)
    assert ranking.simulate(rows, ranking.registered_order, SLOT_COUNT) == registered
    wide = ranking.simulate(rows, ranking.registered_order, 200)
    assert wide["trades_skipped"] == 0 < registered["trades_skipped"]
    assert wide["mean_positions"] > registered["mean_positions"]
    assert 0.0 <= registered["mean_cash_share"] <= wide["mean_cash_share"] <= 1.0


def test_a_book_wide_enough_for_every_signal_has_no_order_spread():
    rows = _crowded_book()
    scores = ranking.point_in_time_scores(rows)
    board = slot_lab.window_board(rows, scores, counts=(SLOT_COUNT, 400))
    narrow, wide = board["counts"]["20"], board["counts"]["400"]
    assert narrow["random_orders"]["count"] == ranking.SLOT_RANDOM_ORDERS
    assert narrow["random_orders"]["spread"] > 0
    assert wide["random_orders"]["spread"] == pytest.approx(0.0, abs=1e-12)
    assert wide["slot_book"]["skipped_share"] == 0
    assert set(wide["rules"]) == set(slot_lab.CONTEXT_RULES)


def _section(medians: dict[str, float], spreads: dict[str, float] | None = None) -> dict:
    return {
        "counts": {
            key: {
                "random_orders": {
                    "median": value,
                    "spread": (spreads or {}).get(key, 0.04),
                }
            }
            for key, value in medians.items()
        }
    }


def _boards(halves: dict[str, float], spreads: dict[str, float]) -> dict:
    block = {
        "whole": _section(halves, spreads),
        "first_half": _section(halves),
        "second_half": _section(halves),
    }
    return {"development": block, "confirmation": json.loads(json.dumps(block))}


def test_choice_rule_needs_return_in_every_half_and_a_halved_spread():
    medians = {"20": 0.10, "40": 0.098, "60": 0.097, "100": 0.090}
    spreads = {"20": 0.04, "40": 0.025, "60": 0.015, "100": 0.01}
    choice = slot_lab.apply_choice_rule(_boards(medians, spreads))
    assert choice["eligible"] == ["60"]
    assert choice["pick"] == "60"
    assert "spread_not_halved_development" in choice["failed"]["40"]
    assert "return_below_20_slot_development_first_half" in choice["failed"]["100"]

    boards = _boards(medians, spreads)
    boards["confirmation"]["second_half"]["counts"]["60"]["random_orders"]["median"] = 0.09
    assert slot_lab.apply_choice_rule(boards)["pick"] is None


def test_slot_count_lab_needs_the_reveal_and_commits_aggregates_only(
    licensed: dict[str, Path],  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(ranking, "WARMUP_SIGNALS", 3)
    repo = make_repo(tmp_path / "repo")
    paths = (licensed["build"], licensed["mid"], licensed["sharadar"])
    with pytest.raises(rehearsal.RehearsalRefused, match="development"):
        rehearsal.slot_count_lab(*paths, repo_root=repo)
    rehearsal.develop(*paths, repo_root=repo)
    with pytest.raises(rehearsal.RehearsalRefused, match="not revealed"):
        rehearsal.slot_count_lab(*paths, repo_root=repo)
    rehearsal.reveal(*paths, repo_root=repo)
    before = (repo / rehearsal.STORE_PATH).read_bytes()

    payload = rehearsal.slot_count_lab(*paths, repo_root=repo)["store"]
    text = (repo / rehearsal.SLOT_COUNT_LAB_PATH).read_text()
    assert (repo / rehearsal.STORE_PATH).read_bytes() == before
    assert payload["exploratory"] is True and payload["evidence"] is False
    assert payload["influences_live"] is False
    assert payload["windows_reproduced"] == {"development": True, "confirmation": True}
    assert payload["rule"]["slot_counts"] == list(slot_lab.SLOT_COUNTS)
    for block in payload["boards"].values():
        assert set(block["whole"]["counts"]) == {str(n) for n in slot_lab.SLOT_COUNTS}
    for ticker in NAMES:
        assert ticker not in text
    assert rehearsal.privacy_violations(payload, NAMES) == []
    assert_word_ticker_safe(payload)
    assert set(payload["choice"]) == {"eligible", "pick", "failed"}
    table = rehearsal.slot_count_lab_table(payload)
    assert len(table) == 2 * len(slot_lab.SLOT_COUNTS)
    assert rehearsal.TITLE_SLOT_COUNT_LAB in {row["title"] for row in rehearsal.findings(repo)}

    store = json.loads(before)
    store["licensed_data"]["deleted_at"] = "2026-12-01T00:00:00+00:00"
    (repo / rehearsal.STORE_PATH).write_text(json.dumps(store))
    with pytest.raises(rehearsal.RehearsalRefused, match="deleted"):
        rehearsal.slot_count_lab(*paths, repo_root=repo)


def test_cli_lists_the_slot_count_lab():
    with pytest.raises(SystemExit):
        rehearsal.main(["slot-count-lab", "--help"])

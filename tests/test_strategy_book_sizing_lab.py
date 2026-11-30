"""Sizing lab: dynamic position sizing and idle cash in a tracker (exploratory)."""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

import pytest
from _lab_privacy_risk import assert_word_ticker_safe
from test_strategy_book_ranking_lab import _crowded_book, _episode
from test_strategy_book_us_rehearsal import NAMES, licensed, make_repo  # noqa: F401

from value_investor import strategy_book_observe as sbo
from value_investor import strategy_book_ranking_lab as ranking
from value_investor import strategy_book_sizing_lab as sizing
from value_investor import strategy_book_us_rehearsal as rehearsal


def _rule(column: str) -> sizing.SizingRule:
    return next(rule for rule in sizing.SIZING_RULES if rule.column == column)


def _tracker(rows: list[dict], daily: float) -> dict[str, float]:
    first = date.fromisoformat(min(r["fill_session"] for r in rows))
    last = date.fromisoformat(max(r["exit_session"] for r in rows))
    return {(first + timedelta(days=n)).isoformat(): daily for n in range((last - first).days + 1)}


def test_rules_are_fixed_paired_and_start_with_the_registered_book():
    columns = [rule.column for rule in sizing.SIZING_RULES]
    assert columns[0] == sizing.BASE_COLUMN == "slots20"
    assert len(columns) == len(set(columns)) == 10
    for rule in sizing.SIZING_RULES:
        if not rule.tracker:
            assert f"{rule.column}_tracker" in columns
        if rule.slots is None:
            assert rule.max_book and rule.max_cash and rule.min_book


def test_registered_rule_without_tracker_is_the_registered_slot_book():
    rows = _crowded_book()
    mine = sizing.simulate(rows, ranking.registered_order, _rule("slots20"))
    theirs = ranking.simulate(rows, ranking.registered_order)
    for key in ("trades_taken", "trades_skipped", "annualised_return", "max_drawdown"):
        assert mine[key] == pytest.approx(theirs[key])
    assert mine["mean_positions"] == pytest.approx(theirs["mean_positions"])
    assert mine["mean_cash_share"] == pytest.approx(theirs["mean_cash_share"])


def test_idle_cash_in_a_rising_tracker_lifts_the_book_and_a_flat_one_costs_the_switch():
    rows = _crowded_book()
    plain = sizing.simulate(rows, ranking.registered_order, _rule("slots60"))
    rising = sizing.simulate(
        rows, ranking.registered_order, _rule("slots60_tracker"), _tracker(rows, 0.001)
    )
    flat = sizing.simulate(
        rows, ranking.registered_order, _rule("slots60_tracker"), _tracker(rows, 0.0)
    )
    assert rising["annualised_return"] > plain["annualised_return"]
    assert flat["annualised_return"] < plain["annualised_return"]
    assert flat["trades_taken"] == plain["trades_taken"]


def test_dynamic_sizing_shrinks_later_trades_in_a_burst_and_skips_below_the_minimum():
    burst = [_episode(f"B{n:03d}", 0, 30, 0.02) for n in range(60)]
    result = sizing.simulate(burst, ranking.registered_order, _rule("dyn5_25"))
    assert 0 < result["trades_taken"] < 60
    assert result["skipped_below_minimum"] == result["trades_skipped"] > 0
    capped = sizing.simulate(burst, ranking.registered_order, _rule("slots20"))
    assert capped["trades_taken"] == 20


def _download(start: date, closes: list[float]) -> sbo.Download:
    return sbo.Download(
        as_of=start + timedelta(days=len(closes)),
        sessions=[start + timedelta(days=n) for n in range(len(closes))],
        closes=closes,
    )


def test_index_counts_members_once_and_clips_bad_bars(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(sizing, "INDEX_MIN_NAMES", 1)
    monkeypatch.setattr(sizing, "TRACKER_ANNUAL_FEE", 0.0)
    start = date(2010, 1, 4)
    calendar = [start + timedelta(days=n) for n in range(4)]
    acc = sizing.IndexAccumulator(calendar)
    both = _download(start, [100.0, 110.0, 110.0, 110.0])
    jumpy = _download(start, [10.0, 10.0, 50.0, 50.0])
    late = _download(start, [20.0, 10.0, 10.0, 10.0])
    acc.add(
        [
            sbo.NameSpec(market="sp500", ticker="AAA", downloads=[both]),
            sbo.NameSpec(market="sp400", ticker="AAA", downloads=[both]),
            sbo.NameSpec(market="sp500", ticker="BBB", downloads=[jumpy]),
            sbo.NameSpec(
                market="sp400",
                ticker="CCC",
                downloads=[late],
                universe=[(calendar[2], calendar[3])],
            ),
        ]
    )
    daily = acc.daily_returns()
    assert daily[calendar[0].isoformat()] == 0.0
    assert daily[calendar[1].isoformat()] == pytest.approx((0.10 + 0.0) / 2)
    assert daily[calendar[2].isoformat()] == pytest.approx((0.0 + sizing.NAME_RETURN_CAP) / 2)
    assert daily[calendar[3].isoformat()] == pytest.approx(0.0)
    alone = sizing.tracker_board(daily, calendar[0].isoformat(), calendar[3].isoformat())
    assert alone["annualised_return"] > 0 and alone["max_drawdown"] == 0.0


def _section(medians: dict[str, float], spreads: dict[str, float] | None = None) -> dict:
    return {
        "columns": {
            key: {"random_orders": {"median": value, "spread": (spreads or {}).get(key, 0.02)}}
            for key, value in medians.items()
        }
    }


def test_choice_rule_needs_every_half_above_and_no_wider_spread():
    medians = {"slots20": 0.10, "dyn5_25_tracker": 0.12, "slots60_tracker": 0.11, "dyn5_10": 0.09}
    spreads = {"slots20": 0.02, "dyn5_25_tracker": 0.01, "slots60_tracker": 0.03, "dyn5_10": 0.01}
    block = {
        "whole": _section(medians, spreads),
        "first_half": _section(medians),
        "second_half": _section(medians),
    }
    boards = {"development": block, "confirmation": json.loads(json.dumps(block))}
    choice = sizing.apply_choice_rule(boards)
    assert choice["pick"] == "dyn5_25_tracker"
    assert "spread_wider_development" in choice["failed"]["slots60_tracker"]
    assert "not_above_registered_confirmation_second_half" in choice["failed"]["dyn5_10"]
    boards["confirmation"]["first_half"]["columns"]["dyn5_25_tracker"]["random_orders"][
        "median"
    ] = 0.10
    assert sizing.apply_choice_rule(boards)["pick"] is None


def test_sizing_lab_needs_the_reveal_and_commits_aggregates_only(
    licensed: dict[str, Path],  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(sizing, "INDEX_MIN_NAMES", 1)
    repo = make_repo(tmp_path / "repo")
    paths = (licensed["build"], licensed["mid"], licensed["sharadar"])
    with pytest.raises(rehearsal.RehearsalRefused, match="development"):
        rehearsal.sizing_lab(*paths, repo_root=repo)
    rehearsal.develop(*paths, repo_root=repo)
    with pytest.raises(rehearsal.RehearsalRefused, match="not revealed"):
        rehearsal.sizing_lab(*paths, repo_root=repo)
    rehearsal.reveal(*paths, repo_root=repo)
    before = (repo / rehearsal.STORE_PATH).read_bytes()

    payload = rehearsal.sizing_lab(*paths, repo_root=repo)["store"]
    text = (repo / rehearsal.SIZING_LAB_PATH).read_text()
    assert (repo / rehearsal.STORE_PATH).read_bytes() == before
    assert payload["exploratory"] is True and payload["evidence"] is False
    assert payload["influences_live"] is False
    assert payload["windows_reproduced"] == {"development": True, "confirmation": True}
    for block in payload["boards"].values():
        assert set(block["whole"]["columns"]) == {r.column for r in sizing.SIZING_RULES}
        assert block["whole"]["tracker_only"]["sessions"] > 0
    for ticker in NAMES:
        assert ticker not in text
    assert rehearsal.privacy_violations(payload, NAMES) == []
    assert_word_ticker_safe(payload)
    assert set(payload["choice"]) == {"eligible", "pick", "failed"}
    table = rehearsal.sizing_lab_table(payload)
    assert len(table) == 2 * (1 + len(sizing.SIZING_RULES))
    assert rehearsal.TITLE_SIZING_LAB in {row["title"] for row in rehearsal.findings(repo)}

    store = json.loads(before)
    store["licensed_data"]["deleted_at"] = "2026-12-01T00:00:00+00:00"
    (repo / rehearsal.STORE_PATH).write_text(json.dumps(store))
    with pytest.raises(rehearsal.RehearsalRefused, match="deleted"):
        rehearsal.sizing_lab(*paths, repo_root=repo)


def test_cli_lists_the_sizing_lab():
    with pytest.raises(SystemExit):
        rehearsal.main(["sizing-lab", "--help"])

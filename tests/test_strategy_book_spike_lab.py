"""Spike lab: sell a held name into a price spike and buy it back (exploratory)."""

from __future__ import annotations

import json
import math
import random
import statistics
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pytest
from _lab_privacy_risk import assert_word_ticker_safe
from test_strategy_book_us_rehearsal import NAMES, licensed, make_repo  # noqa: F401

from value_investor import strategy_book_observe as sbo
from value_investor import strategy_book_spike_lab as spike
from value_investor import strategy_book_us_rehearsal as rehearsal
from value_investor.strategy_book_rules import COLUMN_PRIMARY

COST = 0.00175


def _rule(name: str) -> spike.SpikeRule:
    return next(rule for rule in spike.SPIKE_RULES if rule.name == name)


def _wiggle(n: int, level: float = 100.0, step: float = 0.01) -> list[float]:
    """Closes whose daily returns alternate +step / -step."""
    out = [level]
    for i in range(1, n):
        out.append(out[-1] * (1 + (step if i % 2 else -step)))
    return out


def test_rules_are_fixed_unique_and_validated():
    columns = [rule.column for rule in spike.SPIKE_RULES]
    assert len(columns) == len(set(columns)) == 8
    assert all(column.startswith(spike.LAB_PREFIX) for column in columns)
    assert {rule.k for rule in spike.SPIKE_RULES} == {1, 3, 5}
    assert all(rule.wait == spike.WAIT_SESSIONS for rule in spike.SPIKE_RULES)
    with pytest.raises(ValueError):
        spike.SpikeRule("both", 3, z=2.0, pct=0.1)
    with pytest.raises(ValueError):
        spike.SpikeRule("neither", 3)
    with pytest.raises(ValueError):
        spike.SpikeRule("bad", 3, z=2.0, reference="vwap")


def test_zscore_uses_the_trailing_window_before_the_rise():
    closes = _wiggle(70)
    closes.append(closes[-1] * 1.05)
    series = spike.SpikeSeries(closes)
    t = len(closes) - 1
    daily = [closes[j] / closes[j - 1] - 1 for j in range(t - spike.VOL_WINDOW, t)]
    sigma = statistics.stdev(daily)
    assert series.zscore(1)[t] == pytest.approx(0.05 / sigma)
    k = 3
    rise = closes[t] / closes[t - k] - 1
    daily_k = [
        closes[j] / closes[j - 1] - 1 for j in range(t - k - spike.VOL_WINDOW + 1, t - k + 1)
    ]
    assert series.zscore(k)[t] == pytest.approx(rise / (statistics.stdev(daily_k) * math.sqrt(k)))
    assert np.isnan(series.zscore(1)[spike.VOL_WINDOW - 1])
    assert series.trigger_mask(_rule("k1_z3"))[t]
    assert not series.trigger_mask(_rule("k1_z3"))[t - 1]


def test_triggers_never_read_later_closes():
    rng = random.Random(7)
    closes = [100.0]
    for _ in range(400):
        closes.append(closes[-1] * (1 + rng.gauss(0.0005, 0.02)))
    base = spike.SpikeSeries(closes)
    for cut in (150, 260, 330):
        changed = closes[: cut + 1] + [c * 3.0 for c in closes[cut + 1 :]]
        other = spike.SpikeSeries(changed)
        for rule in spike.SPIKE_RULES:
            assert np.array_equal(
                base.trigger_mask(rule)[: cut + 1], other.trigger_mask(rule)[: cut + 1]
            )
        assert np.allclose(base.sma()[: cut + 1], other.sma()[: cut + 1], equal_nan=True)
        rule = _rule("k3_z2")
        trips = spike.replay(base, rule, 80, cut)
        later = spike.replay(other, rule, 80, cut)
        assert trips == later


def _planted(n: int = 200, at: int = 100, jump: float = 1.12, after: float = 0.995) -> list[float]:
    closes = _wiggle(n, step=0.004)
    level = closes[at - 1]
    closes[at] = closes[at + 1] = level * jump
    for i in range(at + 2, n):
        closes[i] = level * after * (1.004 if i % 2 else 0.996)
    return closes


def test_buy_back_on_reversion_after_the_sale():
    closes = _planted()
    series = spike.SpikeSeries(closes)
    rule = _rule("k1_z3")
    trips = spike.replay(series, rule, 70, 180)
    assert len(trips) == 1
    trip = trips[0]
    assert trip.trigger_index == 100 and trip.sale_index == 101
    assert trip.reference == pytest.approx(closes[99])
    # First close at or below the reference is 102; the buy fills on the next close.
    assert trip.how == spike.HOW_REVERSION and trip.buy_index == 103


def test_buy_back_after_the_wait_and_stay_out_at_the_registered_exit():
    closes = _wiggle(200, step=0.004)
    level = closes[99]
    for i in range(100, 200):
        closes[i] = level * 1.12 * (1.004 if i % 2 else 0.996)
    series = spike.SpikeSeries(closes)
    rule = _rule("k1_z3")
    trips = spike.replay(series, rule, 70, 180)
    assert trips[0].trigger_index == 100
    assert trips[0].how == spike.HOW_WAIT and trips[0].buy_index == 101 + rule.wait
    # A registered exit before the buy-back is due: stay out.
    out = spike.replay(series, rule, 70, 105)
    assert len(out) == 1 and out[0].buy_index is None and out[0].how == spike.HOW_STAYED_OUT
    # A trigger whose sale would land on the registered exit session is not made.
    assert spike.replay(series, rule, 70, 101) == []
    # A spike into the fill close is not a trigger: the trigger must follow the fill.
    assert spike.replay(series, rule, 100, 180) == []


def test_costs_compound_through_round_trips_and_no_trip_is_the_registered_return():
    closes = np.array([100.0, 110.0, 120.0, 100.0, 105.0, 130.0])
    costs = spike.Costs(buy=0.002, sell=0.003, extra_round_trip=0.001, stamp_on_rebuy=0.005)
    hold = spike.score(closes, [], 0, 5, costs)
    assert hold.fair_cost == pytest.approx(1.30 - 1 - 0.005)
    assert hold.gross == pytest.approx(0.30)
    trip = spike.RoundTrip(1, 2, 110.0, 3, spike.HOW_REVERSION)
    out = spike.score(closes, [trip], 0, 5, costs)
    rebuy = 0.002 + 0.001 + 0.005
    wealth = 1.20 * (1 - 0.003) * (1 - rebuy) * 1.30
    assert out.fair_cost == pytest.approx(wealth - 1 - 0.005)
    assert out.gross == pytest.approx(1.2 * 1.3 - 1)
    assert out.trips[0].gain == pytest.approx(1.2 * (1 - 0.003) * (1 - rebuy) - 1)
    assert out.trips[0].reverted and not out.trips[0].missed_runner
    assert out.trips[0].sessions_out == 1
    stayed = spike.score(
        closes, [spike.RoundTrip(1, 2, 110.0, None, spike.HOW_STAYED_OUT)], 0, 5, costs
    )
    assert stayed.fair_cost == pytest.approx(0.20 - 0.005)
    assert stayed.trips[0].gain == pytest.approx(120 / 130 - 1)
    assert stayed.trips[0].missed_runner and not stayed.trips[0].reverted
    assert stayed.trips[0].sessions_out == 3


# --- Synthetic books -------------------------------------------------------------------------

WINDOWS = {
    "development": ("2000-01-01", "2001-12-31"),
    "confirmation": ("2002-01-01", "2003-12-31"),
}


def _book(planted: bool, names: int = 12, seed: int = 11) -> tuple[list, list[dict]]:
    """Daily closes and primary episodes. Planted books spike and revert every 40 sessions."""
    rng = random.Random(seed)
    start = date(1999, 6, 1)
    days = [start + timedelta(days=n) for n in range(5 * 365)]
    specs, episodes = [], []
    for name in range(names):
        ticker = f"Z{name:02d}"
        closes = [100.0]
        for _ in range(1, len(days)):
            closes.append(closes[-1] * (1 + rng.gauss(0.0004, 0.01)))
        if planted:
            for at in range(90 + name, len(days) - 3, 40):
                level = closes[at - 1]
                closes[at] = closes[at + 1] = level * 1.12
                scale = level * 0.99 / closes[at + 2]
                for i in range(at + 2, len(days)):
                    closes[i] *= scale
        download = sbo.Download(as_of=days[-1], sessions=days, closes=closes)
        specs.append(sbo.NameSpec(market="sp500", ticker=ticker, downloads=[download]))
        for fill in range(220 + 3 * name, len(days) - 130, 45):
            exit_index = fill + 90
            gross = closes[exit_index] / closes[fill] - 1
            episodes.append(
                {
                    "market": "sp500",
                    "ticker": ticker,
                    "column": COLUMN_PRIMARY,
                    "status": "closed",
                    "mature": True,
                    "signal_session": days[fill - 1].isoformat(),
                    "fill_session": days[fill].isoformat(),
                    "exit_session": days[exit_index].isoformat(),
                    "decision_return_floor": gross - 2 * COST,
                    "matched_excess": gross - 0.01,
                    "buy_cost_pct": COST,
                    "sell_cost_pct": COST,
                    "held_calendar_days": 90,
                }
            )
    return specs, episodes


def _boards(planted: bool) -> tuple[spike.SpikeReplay, dict]:
    specs, episodes = _book(planted)
    replayer = spike.SpikeReplay()
    replayer.add(specs[:6], [e for e in episodes if e["ticker"] in {s.ticker for s in specs[:6]}])
    replayer.add(specs[6:], [e for e in episodes if e["ticker"] in {s.ticker for s in specs[6:]}])
    boards = rehearsal.suppress_small(spike.lab_boards(replayer.rows, WINDOWS))
    return replayer, boards


def test_a_planted_reverting_spike_is_found_and_picked():
    replayer, boards = _boards(planted=True)
    assert replayer.registered_mismatch == 0 and not replayer.skipped
    choice = spike.apply_choice_rule(boards)
    assert choice["pick"] is not None, choice["failed"]
    assert choice["basis"] == "stress_cost"
    for name in WINDOWS:
        cell = boards[name]["whole"]["variants"][choice["pick"]]
        assert cell["triggers"]["reverted_share"] > 0.5
        assert cell["stress_cost"]["paired"]["mean_difference"] > 0
        assert (
            cell["rehearsal_cost"]["paired"]["mean_difference"]
            > (cell["stress_cost"]["paired"]["mean_difference"])
        )
        assert cell["triggers"]["share_of_held_sessions_out"] > 0
    assert set(choice["eligible"]) | set(choice["failed"]) == {r.column for r in spike.SPIKE_RULES}


def test_noise_is_not_picked():
    replayer, boards = _boards(planted=False)
    assert replayer.registered_mismatch == 0
    whole = boards["development"]["whole"]["variants"]
    assert whole["spike_k1_z2"]["triggers"]["count"] >= 5
    choice = spike.apply_choice_rule(boards)
    assert choice["pick"] is None and choice["eligible"] == []


def test_choice_rule_fails_suppressed_cells_and_takes_the_smaller_window_mean():
    def cell(mean: float | None, median: float | None = 0.0, share: float | None = 0.6) -> dict:
        return {
            "triggers": {"reverted_share": share},
            "stress_cost": {"paired": {"mean_difference": mean, "median_difference": median}},
        }

    def block(variants: dict) -> dict:
        return {label: {"variants": variants} for label in ("whole", "first_half", "second_half")}

    boards = {
        "development": block(
            {
                "spike_a": cell(0.01),
                "spike_b": cell(0.03),
                "spike_c": cell(None),
                "spike_d": cell(0.02, -0.001),
            }
        ),
        "confirmation": block(
            {
                "spike_a": cell(0.02),
                "spike_b": cell(0.005),
                "spike_c": cell(0.05),
                "spike_d": cell(0.02),
            }
        ),
    }
    out = spike.apply_choice_rule(boards)
    assert out["eligible"] == ["spike_a", "spike_b"] and out["pick"] == "spike_a"
    assert "paired_mean_not_above_zero_development_first_half" in out["failed"]["spike_c"]
    assert "paired_median_below_zero_development_second_half" in out["failed"]["spike_d"]
    boards["confirmation"]["whole"]["variants"]["spike_a"]["triggers"]["reverted_share"] = 0.5
    assert spike.apply_choice_rule(boards)["pick"] == "spike_b"


def test_open_and_unfound_episodes_are_counted_not_replayed():
    specs, episodes = _book(planted=False, names=1)
    replayer = spike.SpikeReplay()
    rows = [
        {**episodes[0], "status": "open"},
        {**episodes[1], "ticker": "Z99"},
        {**episodes[2], "exit_session": "1990-01-01"},
        episodes[3],
    ]
    replayer.add(specs, rows)
    assert len(replayer.rows) == 1
    assert dict(replayer.skipped) == {"still_open": 1, "no_closes": 1, "sessions_not_found": 1}


# --- End to end on the licensed fixture ----------------------------------------------------


def test_spike_lab_needs_the_reveal_and_commits_aggregates_only(
    licensed: dict[str, Path],  # noqa: F811
    tmp_path: Path,
):
    repo = make_repo(tmp_path / "repo")
    paths = (licensed["build"], licensed["mid"], licensed["sharadar"])
    with pytest.raises(rehearsal.RehearsalRefused, match="development"):
        rehearsal.spike_lab(*paths, repo_root=repo)
    rehearsal.develop(*paths, repo_root=repo)
    with pytest.raises(rehearsal.RehearsalRefused, match="not revealed"):
        rehearsal.spike_lab(*paths, repo_root=repo)
    rehearsal.reveal(*paths, repo_root=repo)
    before = (repo / rehearsal.STORE_PATH).read_bytes()

    payload = rehearsal.spike_lab(*paths, repo_root=repo)["store"]
    text = (repo / rehearsal.SPIKE_LAB_PATH).read_text()
    assert (repo / rehearsal.STORE_PATH).read_bytes() == before
    assert payload["exploratory"] is True and payload["evidence"] is False
    assert payload["influences_live"] is False
    assert payload["windows_reproduced"] == {"development": True, "confirmation": True}
    assert payload["replay"]["replayed"] > 0
    assert payload["replay"]["registered_return_mismatches"] == 0
    for block in payload["boards"].values():
        assert set(block) == {"whole", "first_half", "second_half", "all_signals"}
        assert set(block["whole"]["variants"]) == {r.column for r in spike.SPIKE_RULES}
        for cell in block["whole"]["variants"].values():
            assert set(cell) == {"triggers", *spike.COST_BASES}
    for ticker in NAMES:
        assert ticker not in text
    assert rehearsal.privacy_violations(payload, NAMES) == []
    assert_word_ticker_safe(payload)
    assert set(payload["choice"]) == {"basis", "eligible", "pick", "failed"}
    assert len(rehearsal.spike_lab_table(payload)) == 2 * len(spike.SPIKE_RULES)
    assert rehearsal.TITLE_SPIKE_LAB in {row["title"] for row in rehearsal.findings(repo)}

    store = json.loads(before)
    store["licensed_data"]["deleted_at"] = "2026-12-01T00:00:00+00:00"
    (repo / rehearsal.STORE_PATH).write_text(json.dumps(store))
    with pytest.raises(rehearsal.RehearsalRefused, match="deleted"):
        rehearsal.spike_lab(*paths, repo_root=repo)


def test_cli_lists_and_runs_the_spike_lab(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    with pytest.raises(SystemExit):
        rehearsal.main(["spike-lab", "--help"])
    seen = {}

    def fake(build, mid_build, sharadar_dir, **kwargs):
        seen.update(build=build, mid=mid_build, sharadar=sharadar_dir, **kwargs)
        return {"store": {"boards": {}, "choice": {"pick": None}}}

    monkeypatch.setattr(rehearsal, "spike_lab", fake)
    argv = ["spike-lab", "--build", "b", "--mid-build", "m", "--sharadar-dir", "s"]
    assert rehearsal.main([*argv, "--batch-size", "7"]) == 0
    assert seen["build"] == Path("b") and seen["batch_size"] == 7
    assert '"pick": null' in capsys.readouterr().out

    def refused(*_args, **_kwargs):
        raise rehearsal.RehearsalRefused("not revealed")

    monkeypatch.setattr(rehearsal, "spike_lab", refused)
    assert rehearsal.main(argv) == 2

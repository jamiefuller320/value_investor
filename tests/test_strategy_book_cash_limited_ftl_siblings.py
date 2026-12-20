"""Cash-limited FTL sibling pair — observe-only portfolio simulation."""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

import pytest

from value_investor.ops_monitor import check_strategy_book_cash_limited_ftl_siblings
from value_investor.strategy_book_cash_limited_ftl_siblings import (
    COLD_START_DATE,
    MIN_STAKE_UNITS,
    PAIR_ID,
    REGISTRATION_A,
    REGISTRATION_B,
    buy_signals,
    refresh_cash_limited_ftl_siblings,
    simulate_cash_book,
)
from value_investor.strategy_book_observe import COLUMN_LADDER, COLUMN_PRIMARY
from value_investor.strategy_book_rules import FORWARD_STATUS_NAME, OBSERVE_STORE_NAME
from value_investor.strategy_book_sibling_slots import (
    SiblingSlotsOccupied,
    active_registrations,
    load_registry,
    occupied_slots,
    register_active_siblings,
)


def _weekdays(start: date, count: int) -> list[date]:
    days: list[date] = []
    cursor = start
    while len(days) < count:
        if cursor.weekday() < 5:
            days.append(cursor)
        cursor += timedelta(days=1)
    return days


def _minimal_repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    data = root / "docs" / "data"
    data.mkdir(parents=True)
    days = _weekdays(date(2026, 12, 15), 80)
    signal = days[5]
    fill = days[6]
    exit_a = days[25]
    exit_b = days[35]
    observe = {
        "events": [
            {
                "market": "ftse350",
                "ticker": "AAA.L",
                "session": signal.isoformat(),
                "fill_session": fill.isoformat(),
                "kind": "filled",
                "column": "primary",
            },
            {
                "market": "ftse350",
                "ticker": "BBB.L",
                "session": signal.isoformat(),
                "fill_session": fill.isoformat(),
                "kind": "filled",
                "column": "primary",
            },
        ],
        "episodes": [
            {
                "market": "ftse350",
                "ticker": "AAA.L",
                "column": COLUMN_PRIMARY,
                "signal_session": signal.isoformat(),
                "fill_session": fill.isoformat(),
                "exit_session": exit_a.isoformat(),
                "fair_cost_return": 0.05,
                "capital_return": 0.05,
                "status": "closed",
                "snapshot": {"signal_rank": 1, "composite_score": 0.9},
            },
            {
                "market": "ftse350",
                "ticker": "AAA.L",
                "column": COLUMN_LADDER,
                "signal_session": signal.isoformat(),
                "fill_session": fill.isoformat(),
                "exit_session": exit_b.isoformat(),
                "fair_cost_return": 0.08,
                "capital_return": 0.08,
                "status": "closed",
                "snapshot": {"signal_rank": 1, "composite_score": 0.9},
            },
            {
                "market": "ftse350",
                "ticker": "BBB.L",
                "column": COLUMN_PRIMARY,
                "signal_session": signal.isoformat(),
                "fill_session": fill.isoformat(),
                "exit_session": exit_a.isoformat(),
                "fair_cost_return": 0.02,
                "capital_return": 0.02,
                "status": "closed",
                "snapshot": {"signal_rank": 2, "composite_score": 0.8},
            },
            {
                "market": "ftse350",
                "ticker": "BBB.L",
                "column": COLUMN_LADDER,
                "signal_session": signal.isoformat(),
                "fill_session": fill.isoformat(),
                "exit_session": exit_b.isoformat(),
                "fair_cost_return": 0.03,
                "capital_return": 0.03,
                "status": "closed",
                "snapshot": {"signal_rank": 2, "composite_score": 0.8},
            },
        ],
    }
    (data / OBSERVE_STORE_NAME).write_text(json.dumps(observe), encoding="utf-8")
    roster = [
        {
            "market": "ftse350",
            "ticker": "AAA.L",
            "session": signal.isoformat(),
            "price_rule": True,
            "outcome": "filled",
            "fill_session": fill.isoformat(),
        },
        {
            "market": "ftse350",
            "ticker": "BBB.L",
            "session": signal.isoformat(),
            "price_rule": True,
            "outcome": "filled",
            "fill_session": fill.isoformat(),
        },
    ]
    (data / FORWARD_STATUS_NAME).write_text(
        json.dumps({"candidates": roster}), encoding="utf-8"
    )
    return root


def test_min_stake_is_ten_units():
    assert MIN_STAKE_UNITS == 10.0


def test_sibling_slot_registry_blocks_third(tmp_path: Path):
    root = tmp_path / "r"
    root.mkdir()
    register_active_siblings(
        root,
        entries=[
            {"registration_id": "a", "pair_id": "x"},
            {"registration_id": "b", "pair_id": "x"},
        ],
    )
    with pytest.raises(SiblingSlotsOccupied):
        register_active_siblings(root, entries=[{"registration_id": "c"}])


def test_refresh_registers_pair_and_differs_exits(tmp_path: Path):
    root = _minimal_repo(tmp_path)
    payload = refresh_cash_limited_ftl_siblings(repo_root=root, persist=True)
    registry = load_registry(root)
    active = active_registrations(registry)
    assert len(active) == 2
    assert {row["registration_id"] for row in active} == {REGISTRATION_A, REGISTRATION_B}
    assert payload.get("capital_epoch_id") == PAIR_ID
    assert payload["book_a"]["trades_taken"] >= 1
    assert payload["book_b"]["trades_taken"] >= 1
    assert payload["comparison"]["time_weighted_return_a_minus_b"] is not None


def test_ops_monitor_check_info(tmp_path: Path):
    root = _minimal_repo(tmp_path)
    rows = check_strategy_book_cash_limited_ftl_siblings(repo_root=root, persist=True)
    assert rows
    assert rows[0].title.endswith("refreshed")
    assert rows[0].auto_fixable is False


def test_slots_occupied_warns_without_overwriting(tmp_path: Path):
    root = _minimal_repo(tmp_path)
    register_active_siblings(
        root,
        entries=[
            {"registration_id": "other-sibling-a"},
            {"registration_id": "other-sibling-b"},
        ],
    )
    from value_investor.strategy_book_cash_limited_ftl_siblings import findings_for_store

    rows = findings_for_store(root, persist=False)
    assert rows[0]["title"] == "Strategy book sibling slots occupied"
    assert "other-sibling" in rows[0]["summary"]


def test_simulate_respects_daily_cap(tmp_path: Path):
    signals = [
        {
            "market": "ftse350",
            "ticker": f"T{i}.L",
            "session": "2026-12-20",
            "fill_session": "2026-12-20",
        }
        for i in range(20)
    ]
    episodes = {
        ("ftse350", f"T{i}.L", "2026-12-20"): {
            "fair_cost_return": 0.01,
            "capital_return": 0.01,
            "exit_session": "2026-12-22",
        }
        for i in range(20)
    }
    calendar = ["2026-12-20", "2026-12-21", "2026-12-22"]
    result = simulate_cash_book(
        signals=signals,
        episode_column=episodes,
        calendar=calendar,
        cold_start=date(2026, 12, 20),
        exit_label=COLUMN_PRIMARY,
        signal_rate_by_day={"2026-12-20": 1},
    )
    assert result["trades_skipped"] >= 1
    reasons = {row["reason"] for row in result["skipped"]}
    assert "daily_spend_cap" in reasons or "insufficient_cash" in reasons
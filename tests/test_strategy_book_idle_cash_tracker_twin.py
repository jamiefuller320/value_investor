"""Idle-cash market tracker twin — fixed-fill portfolio simulation."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from value_investor.strategy_book_idle_cash_tracker_twin import (
    COLD_START_DATE,
    _simulate_fixed_fills_mtm,
)


def _episode(fill: date, exit: date, ret: float) -> dict:
    return {
        "market": "ftse350",
        "ticker": "TST",
        "fill_session": fill.isoformat(),
        "exit_session": exit.isoformat(),
        "fair_cost_return": ret,
        "stake": 100.0,
    }


def test_tracker_lifts_twr_when_cash_sits_between_trades():
    fill = COLD_START_DATE
    exit = fill + timedelta(days=10)
    calendar = [
        fill + timedelta(days=n) for n in range(15) if (fill + timedelta(days=n)).weekday() < 5
    ]
    tracker = {day.isoformat(): 0.002 for day in calendar}
    rows = [_episode(fill, exit, 0.05)]

    cash = _simulate_fixed_fills_mtm(
        episodes=rows,
        calendar=calendar,
        name_by_key={},
        tracker=tracker,
        use_tracker=False,
        scoring_date=calendar[-1],
    )
    trk = _simulate_fixed_fills_mtm(
        episodes=rows,
        calendar=calendar,
        name_by_key={},
        tracker=tracker,
        use_tracker=True,
        scoring_date=calendar[-1],
    )
    assert trk["metrics"]["time_weighted_return"] > cash["metrics"]["time_weighted_return"]
    assert cash["metrics"]["capital_days_return"] == pytest.approx(
        trk["metrics"]["capital_days_return"]
    )

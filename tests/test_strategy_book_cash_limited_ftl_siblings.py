"""Cash-limited FTL sibling books — forward sim, sizing, deposit stop."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

import pytest

from value_investor.strategy_book_cash_limited_ftl_siblings import (
    COLUMN_LADDER,
    COLUMN_PRIMARY,
    COLD_START_DATE,
    DAILY_SPEND_CAP_SHARE,
    MIN_STAKE_UNITS,
    OPENING_RATE_ANCHOR,
    REGISTRATION_A,
    REGISTRATION_B,
    STAKE_DIVISOR_SESSIONS,
    _build_forward_names,
    _mark_to_market,
    _settle_closes,
    _weekday_sessions_between,
    minimum_stake_units,
    opening_rate_design,
    refresh_cash_limited_ftl_siblings,
    simulate_cash_book,
)
from value_investor.strategy_book_rules import STAKE_UNITS
from value_investor.strategy_book_observe import (
    Download,
    F9Fact,
    GateFact,
    MemoFact,
    NameSpec,
    ScreenFact,
    options_for,
)
from value_investor.strategy_book_rules import FAIL_TO_LAUNCH_INDEX

START = date(2026, 12, 1)


def _weekdays(count: int, start: date = START) -> list[date]:
    days: list[date] = []
    cursor = start
    while len(days) < count:
        if cursor.weekday() < 5:
            days.append(cursor)
        cursor += timedelta(days=1)
    return days


def _spec(
    closes: list[float],
    *,
    signal_index: int = 1,
    start: date = START,
) -> NameSpec:
    days = _weekdays(len(closes), start)
    run_day = days[max(signal_index - 1, 0)]
    fill_day = days[min(signal_index + 1, len(days) - 1)]
    return NameSpec(
        market="ftse350",
        ticker="TST",
        sessions=days,
        closes=closes,
        screens=[
            ScreenFact(
                run_date=run_day,
                signal="buy",
                adjusted_signal="buy",
                research_verdict="hold",
            )
        ],
        gates=[GateFact(as_of=run_day, decline="clear", sector="sound")],
        memos=[
            MemoFact(
                finished_at=datetime.combine(fill_day, time(12), tzinfo=UTC),
                verdict="hold",
                rationale="fixture",
            )
        ],
        f9=[
            F9Fact(
                as_of=fill_day,
                key_filing_bodies=True,
                fcf_basis_bound=True,
                overlay_bound=True,
                memo_recent=True,
            )
        ],
    )


def _seed_v0_rate_history(cold: date, *, fills_per_session: int = 1) -> dict[str, int]:
    history = _weekday_sessions_between(OPENING_RATE_ANCHOR, cold - timedelta(days=1))
    return {day.isoformat(): fills_per_session for day in history}


def _signal_row(fill: date, *, signal: date | None = None) -> dict:
    signal = signal or fill
    return {
        "market": "ftse350",
        "ticker": "TST",
        "session": signal.isoformat(),
        "fill_session": fill.isoformat(),
    }


def _run_book(
    *,
    closes: list[float],
    cold_start: date,
    fill: date,
    signal_rate: dict[str, int],
    exit_column: str = COLUMN_LADDER,
    merge_v0_seed: bool = True,
) -> dict:
    spec = _spec(closes, signal_index=1, start=cold_start)
    opts = options_for("forward")
    opts.apply_gates = False
    opts.apply_memo = False
    opts.apply_f9 = False
    opts.entry_not_before = cold_start
    names, by_key = _build_forward_names([spec], opts)
    cal = [d for d in spec.sessions or [] if d >= cold_start]
    cal_text = [d.isoformat() for d in cal]
    merged_rate = dict(signal_rate)
    if merge_v0_seed:
        seeded = _seed_v0_rate_history(cold_start)
        seeded.update(signal_rate)
        merged_rate = seeded
    return simulate_cash_book(
        names=names,
        name_by_key=by_key,
        calendar=cal,
        calendar_text=cal_text,
        options=opts,
        signals=[_signal_row(fill)],
        cold_start=cold_start,
        exit_column=exit_column,
        signal_rate_by_day=merged_rate,
        scoring_date=cal[-1],
        min_stake=MIN_STAKE_UNITS,
    )


def test_opening_rate_seed_from_pre_cold_forward_fills() -> None:
    cold = date(2026, 12, 22)
    history = _weekday_sessions_between(OPENING_RATE_ANCHOR, cold - timedelta(days=1))
    signals_by_day = {day.isoformat(): 1 for day in history}
    design = opening_rate_design(signals_by_day, anchor=OPENING_RATE_ANCHOR, cold_start=cold)
    assert design["fill_count_since_anchor"] == len(history)
    assert design["opening_stake_guess_units"] == STAKE_UNITS
    assert design["seeded_rate_at_cold_start"] == pytest.approx(1.0)


def test_first_post_cold_start_signal_stake_near_nominal_100() -> None:
    cold = date(2026, 12, 22)
    days = _weekdays(3, cold)
    fill = days[0]
    history = _weekday_sessions_between(OPENING_RATE_ANCHOR, cold - timedelta(days=1))
    rate_hist = {day.isoformat(): 1 for day in history}
    rate_hist[fill.isoformat()] = 1
    spec = _spec([100.0, 100.0, 100.0], signal_index=0, start=cold)
    opts = options_for("forward")
    opts.apply_gates = False
    opts.apply_memo = False
    opts.apply_f9 = False
    opts.entry_not_before = cold
    names, by_key = _build_forward_names([spec], opts)
    book = simulate_cash_book(
        names=names,
        name_by_key=by_key,
        calendar=days,
        calendar_text=[d.isoformat() for d in days],
        options=opts,
        signals=[_signal_row(fill)],
        cold_start=cold,
        exit_column=COLUMN_LADDER,
        signal_rate_by_day=rate_hist,
        scoring_date=days[-1],
        min_stake=MIN_STAKE_UNITS,
    )
    opening = book["deposits"][0]["amount"]
    assert opening == pytest.approx(STAKE_UNITS * STAKE_DIVISOR_SESSIONS)
    assert book["trades_taken"] == 1
    assert book["taken"][0]["stake"] == pytest.approx(STAKE_UNITS, rel=0.02)
    assert not any(row.get("reason") == "insufficient_cash" for row in book["skipped"])


def test_minimum_stake_follows_fair_cost_model() -> None:
    units, rationale = minimum_stake_units()
    assert units == 1.0
    assert "no per-order fixed fee" in rationale.lower() or "proportional" in rationale.lower()
    assert MIN_STAKE_UNITS == units


def test_cash_sizing_and_daily_cap_use_available_cash_only() -> None:
    cold = START
    days = _weekdays(3, cold)
    fill = days[2]
    rate: dict[str, int] = {}
    pre_cold = _weekday_sessions_between(OPENING_RATE_ANCHOR, cold - timedelta(days=1))
    for day in pre_cold[:-3]:
        rate[day.isoformat()] = 0
    for day in pre_cold[-3:]:
        rate[day.isoformat()] = 1
    rate[fill.isoformat()] = 1
    book = _run_book(
        closes=[100.0] * len(days),
        cold_start=cold,
        fill=fill,
        signal_rate=rate,
        merge_v0_seed=False,
    )
    assert book["trades_taken"] == 1
    stake = book["taken"][0]["stake"]
    pre_entry_cash = book["metrics"]["end_cash"] + stake
    from value_investor.strategy_book_cash_limited_ftl_siblings import (
        _trailing_signal_rate_at_session,
    )

    rate_at_fill = _trailing_signal_rate_at_session(
        rate, fill, earliest=OPENING_RATE_ANCHOR
    )
    uncapped = pre_entry_cash / (rate_at_fill * STAKE_DIVISOR_SESSIONS)
    cap = DAILY_SPEND_CAP_SHARE * pre_entry_cash
    assert uncapped > cap
    assert stake == pytest.approx(cap)
    assert stake == pytest.approx(min(uncapped, cap))


def test_forward_takes_still_open_episode_and_marks_daily() -> None:
    cold = START
    days = _weekdays(8, cold)
    fill = days[1]
    # Rise after entry; avoid quick ladder exit.
    closes = [100.0, 100.0, 100.0, 102.0, 104.0, 106.0, 108.0, 110.0]
    rate = dict(_seed_v0_rate_history(cold))
    rate[fill.isoformat()] = rate.get(fill.isoformat(), 0) + 1
    spec = _spec(closes, signal_index=1, start=cold)
    opts = options_for("forward")
    opts.apply_gates = False
    opts.apply_memo = False
    opts.apply_f9 = False
    opts.entry_not_before = cold
    names, _ = _build_forward_names([spec], opts)
    name = names[0]
    cal = [d for d in days if d >= cold]
    book = simulate_cash_book(
        names=names,
        name_by_key={f"{spec.market}:{spec.ticker}": name},
        calendar=cal,
        calendar_text=[d.isoformat() for d in cal],
        options=opts,
        signals=[_signal_row(fill)],
        cold_start=cold,
        exit_column=COLUMN_LADDER,
        signal_rate_by_day=rate,
        scoring_date=cal[-1],
        min_stake=1.0,
    )
    assert book["trades_taken"] == 1
    assert book["open_managed"] >= 1
    open_pos = name.open_positions[0]
    assert open_pos.status == "open"
    session_after_rise = days[4]
    cash_after_fill = book["metrics"]["end_cash"]
    nav_mark = _mark_to_market(cash_after_fill, names, {id(open_pos)}, session_after_rise)
    cost_nav = cash_after_fill + open_pos.stake
    assert nav_mark > cost_nav


def test_settle_closes_and_deposit_stop_count_gross_proceeds() -> None:
    stake = 100.0
    ret = 0.5
    gross = stake * (1.0 + ret)
    month_spend = 80.0
    net_profit = stake * ret
    assert gross >= month_spend
    assert net_profit < month_spend

    from value_investor.strategy_book_observe import _Position

    position = _Position(
        market="ftse350",
        ticker="TST",
        column=COLUMN_LADDER,
        signal_session=START,
        fill_session=START + timedelta(days=1),
        entry_first_seen=100.0,
        status="closed",
        exit_session=START + timedelta(days=2),
        fair_cost_return=ret,
        capital_return=ret,
        stake=stake,
    )
    names = [
        type(
            "N",
            (),
            {
                "positions": [position],
            },
        )()
    ]
    proceeds_map: dict[str, float] = {}
    closed: list[dict] = []
    cash = _settle_closes(
        names=names,  # type: ignore[arg-type]
        managed={id(position)},
        settled=set(),
        session=position.exit_session,
        cash=0.0,
        exit_proceeds_by_day=proceeds_map,
        closed_episodes=closed,
        exit_column=COLUMN_LADDER,
    )
    assert cash == pytest.approx(gross)
    assert proceeds_map[position.exit_session.isoformat()] == pytest.approx(gross)


@pytest.fixture()
def minimal_repo(tmp_path: Path) -> Path:
    root = tmp_path
    (root / "docs" / "data").mkdir(parents=True)
    reg = {
        "schema_version": 1,
        "entries": [
            {"registration_id": REGISTRATION_A, "slot": 1, "pair_id": "cash-ftl-pair"},
            {"registration_id": REGISTRATION_B, "slot": 2, "pair_id": "cash-ftl-pair"},
        ],
    }
    (root / "docs" / "data" / "strategy_book_sibling_slots.json").write_text(
        json.dumps(reg), encoding="utf-8"
    )
    for rid in (REGISTRATION_A, REGISTRATION_B):
        (root / "docs" / "data" / f"{rid}_registration.json").write_text(
            json.dumps({"registration_id": rid}), encoding="utf-8"
        )
    observe = {"signals": [], "v0_buy_signals": []}
    (root / "docs" / "data" / "strategy_book_observe.json").write_text(
        json.dumps(observe), encoding="utf-8"
    )
    (root / "docs" / "data" / "strategy_book_forward_status.json").write_text(
        json.dumps({"ready": False}), encoding="utf-8"
    )
    return root


def test_refresh_persists_empty_signal_store(minimal_repo: Path) -> None:
    (minimal_repo / "docs" / "data" / "strategy_book_registration.json").write_text(
        json.dumps({"signed": False}), encoding="utf-8"
    )
    out = refresh_cash_limited_ftl_siblings(repo_root=minimal_repo, persist=False)
    assert out["signal_count"] == 0
    assert "book_a" in out and "book_b" in out


def test_ladder_vs_primary_differ_on_ftl_column() -> None:
    assert COLUMN_PRIMARY != COLUMN_LADDER
    assert FAIL_TO_LAUNCH_INDEX == 63
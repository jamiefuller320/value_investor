"""Cash-limited sibling pair: primary FTL vs ladder_no_deadline (observe-only).

Two sealed siblings registered in ``strategy_book_sibling_slots.json`` that take
every forward primary buy signal, size with available cash, and differ only on
whether session-63 fail-to-launch exits fire. ``influences_live`` is false.

See ``docs/ops/strategy-book-cash-limited-ftl-siblings.md``.
"""

from __future__ import annotations

import argparse
import json
import math
import statistics
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from value_investor.storage import read_json, write_json
from value_investor.strategy_book_memo_ranking_shadow import collect_candidates
from value_investor.strategy_book_observe import (
    COLUMN_LADDER,
    COLUMN_PRIMARY,
    capital_days_return,
)
from value_investor.strategy_book_rules import (
    CAPITAL_YEAR_DAYS,
    FAIL_TO_LAUNCH_INDEX,
    FORWARD_STATUS_NAME,
    OBSERVE_STORE_NAME,
    STAKE_UNITS,
)
from value_investor.strategy_book_signals import repo_paths
from value_investor.strategy_book_sibling_slots import (
    SiblingSlotsOccupied,
    assert_slots_available,
    load_registry,
    occupied_slots,
    register_active_siblings,
)

CAPITAL_EPOCH_ID = "cash-limited-ftl-pair-v0"
FREEZE_MARKER_ID = "cash-limited-ftl-pair-seal-2026-12-20"
COLD_START_DATE = date(2026, 12, 20)

REGISTRATION_A = "sibling-cash-limited-ftl-primary-v0"
REGISTRATION_B = "sibling-cash-limited-ftl-no-deadline-v0"
PAIR_ID = "cash-limited-ftl-pair-v0"

LEARNING_QUESTION = (
    "In a cash-limited book that buys every primary buy signal at the same entry "
    "and fill sessions as owner-strategy-book-v0, does dropping the 63-session "
    "fail-to-launch sale beat keeping it once stuck-cash opportunity cost and "
    "recycling into later signals are counted?"
)

TRAILING_SIGNAL_SESSIONS = 60
STAKE_DIVISOR_SESSIONS = 21
DAILY_SPEND_CAP_SHARE = 0.12
SESSIONS_PER_MONTH = 21

# Minimum stake: 10% of fixed-stake v0 (100 units). Matches the paper-fund dust
# floor (`min_rebalance_notional_gbp` = 10) so each name stays above noise notional
# under fair %-of-notional costs (see docs/ops/market-trading-costs.md).
MIN_STAKE_UNITS = STAKE_UNITS * 0.1

STORE_NAME = "strategy_book_cash_limited_ftl_siblings.json"
REGISTRATION_A_PATH = "docs/data/strategy_book_sibling_cash_ftl_primary_registration.json"
REGISTRATION_B_PATH = "docs/data/strategy_book_sibling_cash_ftl_no_deadline_registration.json"
OPS_DOC = "docs/ops/strategy-book-cash-limited-ftl-siblings.md"

TITLE_REFRESHED = "Strategy book cash-limited FTL sibling pair refreshed"
TITLE_FAILED = "Strategy book cash-limited FTL sibling pair failed"
TITLE_SLOTS_BUSY = "Strategy book sibling slots occupied"

SKIP_REASONS = frozenset(
    {
        "daily_spend_cap",
        "insufficient_cash",
        "below_minimum_stake",
    }
)


def _utcnow() -> datetime:
    return datetime.now(UTC)


def store_path(repo_root: Path) -> Path:
    return Path(repo_root) / "docs" / "data" / STORE_NAME


def _iso(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, date):
        return value.isoformat()
    return str(value).strip()


def _parse_day(text: str) -> date:
    return date.fromisoformat(text[:10])


def _episode_key(episode: dict[str, Any]) -> tuple[str, str, str]:
    return (
        str(episode.get("market") or ""),
        str(episode.get("ticker") or ""),
        _iso(episode.get("signal_session")),
    )


def _rank_key(row: dict[str, Any], episode_map: dict[tuple[str, str, str], dict[str, Any]]) -> tuple:
    fill = _iso(row.get("fill_session"))
    market = str(row.get("market") or "")
    ticker = str(row.get("ticker") or "")
    session = _iso(row.get("session"))
    episode = episode_map.get((market, ticker, session))
    snap = episode.get("snapshot") if isinstance(episode, dict) else {}
    if not isinstance(snap, dict):
        snap = {}
    rank = snap.get("signal_rank")
    composite = snap.get("composite_score")
    rank_sort = float(rank) if rank is not None else 1e9
    comp_sort = -float(composite) if composite is not None else 0.0
    return (fill, rank_sort, comp_sort, market, ticker)


def buy_signals(
    events: list[dict[str, Any]] | None,
    episodes: list[dict[str, Any]] | None,
    roster: list[dict[str, Any]] | None,
    *,
    episode_map: dict[tuple[str, str, str], dict[str, Any]],
    not_before: date,
) -> list[dict[str, Any]]:
    """Gate-passing primary buy signals (filled or would-have-filled without slot cap)."""
    candidates = collect_candidates(events, episodes, roster)
    rows: list[dict[str, Any]] = []
    for row in candidates:
        if row.get("role") != "primary":
            continue
        if row.get("disposition") not in {"filled", "skipped_no_slot"}:
            continue
        session = _iso(row.get("session"))
        if not session or _parse_day(session) < not_before:
            continue
        fill = _iso(row.get("fill_session"))
        if not fill:
            episode = episode_map.get(
                (str(row.get("market")), str(row.get("ticker")), session)
            )
            if episode:
                fill = _iso(episode.get("fill_session"))
        if not fill:
            continue
        row = dict(row)
        row["fill_session"] = fill
        rows.append(row)
    rows.sort(key=lambda r: _rank_key(r, episode_map))
    return rows


def _episode_maps(episodes: list[dict[str, Any]] | None) -> dict[str, dict[tuple[str, str, str], dict[str, Any]]]:
    out: dict[str, dict[tuple[str, str, str], dict[str, Any]]] = {
        COLUMN_PRIMARY: {},
        COLUMN_LADDER: {},
    }
    for episode in episodes or []:
        if not isinstance(episode, dict):
            continue
        column = str(episode.get("column") or "")
        if column not in out:
            continue
        out[column][_episode_key(episode)] = episode
    return out


def _trailing_signal_rate(signals_by_day: dict[str, int], calendar: list[str], index: int) -> float:
    if index < 1:
        return 0.0
    end = index
    start = max(0, end - TRAILING_SIGNAL_SESSIONS)
    window = calendar[start:end]
    if not window:
        return 0.0
    count = sum(signals_by_day.get(day, 0) for day in window)
    return count / len(window)


def _month_start_sessions(calendar: list[str]) -> list[int]:
    """Indices of the first session in each calendar month on the walk calendar."""
    marks: list[int] = []
    prev_month: tuple[int, int] | None = None
    for index, day_text in enumerate(calendar):
        day = _parse_day(day_text)
        key = (day.year, day.month)
        if key != prev_month:
            marks.append(index)
            prev_month = key
    return marks


def _time_weighted_return(
    calendar: list[str], nav: list[float], flows: dict[str, float]
) -> float | None:
    if len(nav) < 2:
        return None
    chain = 1.0
    for index in range(1, len(calendar)):
        start_nav = nav[index - 1]
        end_nav = nav[index]
        if start_nav <= 0:
            continue
        flow = float(flows.get(calendar[index], 0.0))
        chain *= (end_nav - flow) / start_nav
    return chain - 1.0


def _annualise_simple(ratio: float | None, span_days: int) -> float | None:
    if ratio is None or span_days <= 0:
        return None
    base = 1.0 + ratio
    if base <= 0:
        return None
    return base ** (CAPITAL_YEAR_DAYS / span_days) - 1.0


@dataclass
class _OpenPosition:
    stake: float
    fill_session: str
    exit_session: str
    ret: float
    capital_return: float | None
    held_days: int
    market: str
    ticker: str
    signal_session: str


def simulate_cash_book(
    *,
    signals: list[dict[str, Any]],
    episode_column: dict[tuple[str, str, str], dict[str, Any]],
    calendar: list[str],
    cold_start: date,
    exit_label: str,
    signal_rate_by_day: dict[str, int] | None = None,
) -> dict[str, Any]:
    """One sibling book: cash sizing, pseudo-deposit ramp, skipped-signal log."""
    by_fill: dict[str, list[dict[str, Any]]] = defaultdict(list)
    signals_by_day: dict[str, int] = defaultdict(int)
    for row in signals:
        fill = _iso(row.get("fill_session"))
        if not fill:
            continue
        by_fill[fill].append(row)
    for day, count in (signal_rate_by_day or {}).items():
        signals_by_day[day] = count

    # Bootstrap monthly spend from first month signal count after cold start.
    initial_rate = 0.0
    for row in signals:
        if _parse_day(_iso(row.get("fill_session"))) >= cold_start:
            initial_rate = max(initial_rate, 1.0)
            break
    if initial_rate <= 0 and signals:
        initial_rate = max(1.0, len(signals) / max(len(calendar), 1))

    stake_guess = STAKE_UNITS
    cash = 0.0
    deposits: list[dict[str, Any]] = []
    deposit_flows: dict[str, float] = {}
    deposits_stopped = False
    month_starts = _month_start_sessions(calendar)
    month_start_index = 0

    open_positions: list[_OpenPosition] = []
    skipped: list[dict[str, Any]] = []
    taken: list[dict[str, Any]] = []
    closed_episodes: list[dict[str, Any]] = []
    nav_path: list[float] = []
    cash_path: list[float] = []
    stake_path: list[float] = []
    exit_proceeds_by_day: dict[str, float] = defaultdict(float)
    opening_applied = False

    def invested_nav() -> float:
        return cash + sum(position.stake for position in open_positions)

    for index, session in enumerate(calendar):
        if _parse_day(session) >= cold_start and not opening_applied:
            rate = _trailing_signal_rate(signals_by_day, calendar, index + 1) or initial_rate
            avg_stake = statistics.fmean(stake_path) if stake_path else stake_guess
            opening_cash = rate * avg_stake * SESSIONS_PER_MONTH
            cash = opening_cash
            deposits.append(
                {
                    "session": session,
                    "amount": opening_cash,
                    "kind": "opening_one_month_expected_spend",
                    "trailing_signal_rate": rate,
                    "average_stake": avg_stake,
                }
            )
            deposit_flows[session] = opening_cash
            opening_applied = True

        # Monthly deposit credit (identical ramp rule for both books).
        while month_start_index < len(month_starts) and month_starts[month_start_index] == index:
            month_day = calendar[index]
            if _parse_day(month_day) >= cold_start and opening_applied and not deposits_stopped:
                rate = _trailing_signal_rate(signals_by_day, calendar, index + 1)
                avg_stake = statistics.fmean(stake_path) if stake_path else stake_guess
                month_spend = rate * avg_stake * SESSIONS_PER_MONTH
                if month_start_index > 0:
                    credit = rate * avg_stake
                    cash += credit
                    deposits.append(
                        {
                            "session": month_day,
                            "amount": credit,
                            "kind": "monthly_ramp",
                            "trailing_signal_rate": rate,
                            "average_stake": avg_stake,
                            "month_spend_target": month_spend,
                        }
                    )
                    deposit_flows[month_day] = deposit_flows.get(month_day, 0.0) + credit
                trailing_start = max(0, index - SESSIONS_PER_MONTH)
                trailing_days = calendar[trailing_start:index]
                exit_sum = sum(exit_proceeds_by_day.get(d, 0.0) for d in trailing_days)
                if month_start_index > 0 and exit_sum >= month_spend and month_spend > 0:
                    deposits_stopped = True
            month_start_index += 1

        # Exits at session open (release stake × (1+ret)).
        still: list[_OpenPosition] = []
        for position in open_positions:
            if position.exit_session == session:
                proceeds = position.stake * (1.0 + position.ret)
                cash += proceeds
                exit_proceeds_by_day[session] += max(proceeds - position.stake, 0.0)
                closed_episodes.append(
                    {
                        "stake": position.stake,
                        "capital_return": position.capital_return
                        if position.capital_return is not None
                        else position.ret,
                        "held_calendar_days": position.held_days,
                        "market": position.market,
                        "ticker": position.ticker,
                        "signal_session": position.signal_session,
                        "fill_session": position.fill_session,
                        "exit_session": position.exit_session,
                        "column": exit_label,
                    }
                )
            else:
                still.append(position)
        open_positions = still

        # Entries.
        if _parse_day(session) >= cold_start:
            daily_cap = DAILY_SPEND_CAP_SHARE * max(cash, invested_nav())
            day_spend = 0.0
            for row in by_fill.get(session, []):
                market = str(row.get("market") or "")
                ticker = str(row.get("ticker") or "")
                signal_session = _iso(row.get("session"))
                episode = episode_column.get((market, ticker, signal_session))
                if episode is None:
                    skipped.append(
                        {
                            "market": market,
                            "ticker": ticker,
                            "signal_session": signal_session,
                            "fill_session": session,
                            "reason": "missing_exit_episode",
                        }
                    )
                    continue
                ret = episode.get("fair_cost_return")
                if ret is None:
                    skipped.append(
                        {
                            "market": market,
                            "ticker": ticker,
                            "signal_session": signal_session,
                            "fill_session": session,
                            "reason": "open_no_return_yet",
                        }
                    )
                    continue
                nav = invested_nav()
                rate = _trailing_signal_rate(signals_by_day, calendar, index + 1)
                target_stake = nav / (rate * STAKE_DIVISOR_SESSIONS) if rate > 0 and nav > 0 else MIN_STAKE_UNITS
                stake = min(target_stake, cash)
                if day_spend + stake > daily_cap:
                    if daily_cap <= day_spend:
                        skipped.append(
                            {
                                "market": market,
                                "ticker": ticker,
                                "signal_session": signal_session,
                                "fill_session": session,
                                "reason": "daily_spend_cap",
                            }
                        )
                        continue
                    stake = max(daily_cap - day_spend, 0.0)
                if stake < MIN_STAKE_UNITS:
                    skipped.append(
                        {
                            "market": market,
                            "ticker": ticker,
                            "signal_session": signal_session,
                            "fill_session": session,
                            "reason": "below_minimum_stake"
                            if stake > 0
                            else "insufficient_cash",
                        }
                    )
                    continue
                cash -= stake
                day_spend += stake
                exit_session = _iso(episode.get("exit_session")) or session
                held = max((_parse_day(exit_session) - _parse_day(session)).days, 1)
                cap_ret = episode.get("capital_return")
                if cap_ret is None:
                    cap_ret = ret
                position = _OpenPosition(
                    stake=stake,
                    fill_session=session,
                    exit_session=exit_session,
                    ret=float(ret),
                    capital_return=float(cap_ret) if cap_ret is not None else None,
                    held_days=held,
                    market=market,
                    ticker=ticker,
                    signal_session=signal_session,
                )
                open_positions.append(position)
                taken.append(
                    {
                        "market": market,
                        "ticker": ticker,
                        "signal_session": signal_session,
                        "fill_session": session,
                        "exit_session": exit_session,
                        "stake": stake,
                        "fair_cost_return": float(ret),
                        "exit_reason": episode.get("exit_reason"),
                    }
                )
                stake_path.append(stake)

        end_nav = invested_nav()
        nav_path.append(end_nav)
        cash_path.append(cash / end_nav if end_nav > 0 else 1.0)

    episodes_for_cdr = list(closed_episodes)
    for position in open_positions:
        ret = position.capital_return if position.capital_return is not None else position.ret
        episodes_for_cdr.append(
            {
                "stake": position.stake,
                "capital_return": ret,
                "held_calendar_days": position.held_days,
                "market": position.market,
                "ticker": position.ticker,
                "signal_session": position.signal_session,
                "fill_session": position.fill_session,
                "exit_session": position.exit_session,
                "column": exit_label,
            }
        )

    span_days = 1
    if len(calendar) >= 2:
        span_days = max((_parse_day(calendar[-1]) - _parse_day(calendar[0])).days, 1)
    twr = _time_weighted_return(calendar, nav_path, deposit_flows)
    idle_share = statistics.fmean([1.0 - share for share in cash_path]) if cash_path else None
    avg_stake = statistics.fmean(stake_path) if stake_path else None
    return {
        "exit_column": exit_label,
        "registration_id": REGISTRATION_A if exit_label == COLUMN_PRIMARY else REGISTRATION_B,
        "trades_taken": len(taken),
        "trades_skipped": len(skipped),
        "skipped": skipped,
        "taken": taken,
        "deposits": deposits,
        "deposits_stopped": deposits_stopped,
        "metrics": {
            "time_weighted_return": twr,
            "time_weighted_return_annualised": _annualise_simple(twr, span_days),
            "capital_days_return": capital_days_return(episodes_for_cdr),
            "idle_cash_share": idle_share,
            "average_stake": avg_stake,
            "end_nav": nav_path[-1] if nav_path else cash,
            "min_stake_units": MIN_STAKE_UNITS,
        },
    }


def build_calendar(episodes: list[dict[str, Any]], cold_start: date) -> list[str]:
    days = {
        _iso(ep.get("fill_session"))
        for ep in episodes
        if ep.get("column") == COLUMN_PRIMARY and _iso(ep.get("fill_session"))
    }
    days |= {
        _iso(ep.get("exit_session"))
        for ep in episodes
        if ep.get("column") == COLUMN_PRIMARY and _iso(ep.get("exit_session"))
    }
    days |= {
        _iso(ep.get("signal_session"))
        for ep in episodes
        if ep.get("column") == COLUMN_PRIMARY and _iso(ep.get("signal_session"))
    }
    ordered = sorted(day for day in days if day and _parse_day(day) >= cold_start)
    if not ordered:
        ordered = [cold_start.isoformat()]
    return ordered


def refresh_cash_limited_ftl_siblings(
    *,
    repo_root: Path,
    now: datetime | None = None,
    persist: bool = True,
    register_if_empty: bool = True,
) -> dict[str, Any]:
    moment = now or _utcnow()
    root = Path(repo_root)
    paths = repo_paths(root)
    registry = load_registry(root)
    occupied = occupied_slots(registry)
    if register_if_empty and len(occupied) == 0:
        register_active_siblings(
            root,
            entries=[
                {
                    "registration_id": REGISTRATION_A,
                    "capital_epoch_id": CAPITAL_EPOCH_ID,
                    "freeze_marker_id": FREEZE_MARKER_ID,
                    "learning_question": LEARNING_QUESTION,
                    "ops_doc": OPS_DOC,
                    "pair_id": PAIR_ID,
                    "sealed_at": COLD_START_DATE.isoformat(),
                },
                {
                    "registration_id": REGISTRATION_B,
                    "capital_epoch_id": CAPITAL_EPOCH_ID,
                    "freeze_marker_id": FREEZE_MARKER_ID,
                    "learning_question": LEARNING_QUESTION,
                    "ops_doc": OPS_DOC,
                    "pair_id": PAIR_ID,
                    "sealed_at": COLD_START_DATE.isoformat(),
                },
            ],
            persist=persist,
        )
        registry = load_registry(root)
    elif occupied and not all(
        row.get("pair_id") == PAIR_ID or row.get("registration_id") in {REGISTRATION_A, REGISTRATION_B}
        for row in occupied
    ):
        raise SiblingSlotsOccupied(
            "Sibling slots held by another registration: "
            + ", ".join(f"{r.get('slot')}={r.get('registration_id')}" for r in occupied)
        )

    observe_path = paths.data / OBSERVE_STORE_NAME
    status_path = paths.data / FORWARD_STATUS_NAME
    observe = read_json(observe_path) if observe_path.is_file() else None
    status = read_json(status_path) if status_path.is_file() else None
    if not observe or not status:
        raise FileNotFoundError(
            "strategy_book_observe.json and strategy_book_forward_status.json required"
        )

    episodes = list(observe.get("episodes") or [])
    maps = _episode_maps(episodes)
    primary_map = maps[COLUMN_PRIMARY]
    ladder_map = maps[COLUMN_LADDER]
    events = list(observe.get("events") or [])
    roster = list(status.get("candidates") or [])
    signals = buy_signals(
        events,
        episodes,
        roster,
        episode_map=primary_map,
        not_before=COLD_START_DATE,
    )
    rate_signals = buy_signals(
        events,
        episodes,
        roster,
        episode_map=primary_map,
        not_before=date(2000, 1, 1),
    )
    calendar = build_calendar(episodes, COLD_START_DATE)
    # Extend calendar for trailing-rate warmup when cold start follows forward history.
    for row in rate_signals:
        fill = _iso(row.get("fill_session"))
        if fill and fill not in calendar:
            calendar.append(fill)
    calendar = sorted(calendar)
    signals_by_day_all: dict[str, int] = defaultdict(int)
    for row in rate_signals:
        fill = _iso(row.get("fill_session"))
        if fill:
            signals_by_day_all[fill] += 1

    book_a = simulate_cash_book(
        signals=signals,
        episode_column=primary_map,
        calendar=calendar,
        cold_start=COLD_START_DATE,
        exit_label=COLUMN_PRIMARY,
        signal_rate_by_day=dict(signals_by_day_all),
    )
    book_b = simulate_cash_book(
        signals=signals,
        episode_column=ladder_map,
        calendar=calendar,
        cold_start=COLD_START_DATE,
        exit_label=COLUMN_LADDER,
        signal_rate_by_day=dict(signals_by_day_all),
    )

    def _delta(a: Any, b: Any) -> float | None:
        if a is None or b is None:
            return None
        return float(a) - float(b)

    comparison = {
        "time_weighted_return_a_minus_b": _delta(
            book_a["metrics"].get("time_weighted_return"),
            book_b["metrics"].get("time_weighted_return"),
        ),
        "capital_days_return_a_minus_b": _delta(
            book_a["metrics"].get("capital_days_return"),
            book_b["metrics"].get("capital_days_return"),
        ),
        "idle_cash_share_a_minus_b": _delta(
            book_a["metrics"].get("idle_cash_share"),
            book_b["metrics"].get("idle_cash_share"),
        ),
        "average_stake_a_minus_b": _delta(
            book_a["metrics"].get("average_stake"),
            book_b["metrics"].get("average_stake"),
        ),
        "sign": "a_minus_b",
        "book_a_exit": f"primary_with_session_{FAIL_TO_LAUNCH_INDEX}_ftl",
        "book_b_exit": "ladder_no_deadline",
    }

    payload: dict[str, Any] = {
        "schema_version": 1,
        "capital_epoch_id": CAPITAL_EPOCH_ID,
        "freeze_marker_id": FREEZE_MARKER_ID,
        "cold_start_session": COLD_START_DATE.isoformat(),
        "learning_question": LEARNING_QUESTION,
        "influences_live": False,
        "observe_only": True,
        "owner_approved_depart_fixed_stake_v0": "2026-12-20",
        "sizing": {
            "stake_formula": "available_cash / (trailing_60_session_mean_signals * 21)",
            "daily_spend_cap_share": DAILY_SPEND_CAP_SHARE,
            "min_stake_units": MIN_STAKE_UNITS,
            "min_stake_rationale": (
                "10% of fixed-stake v0 (100 units); aligns with paper-fund min notional £10 "
                "so fair %-of-notional costs stay decision-grade."
            ),
            "rank_order": "signal_session fill_session, signal_rank, composite_score, market, ticker",
            "pseudo_deposit": {
                "opening": "one_month = trailing_signal_rate * average_stake * 21",
                "monthly_credit": "trailing_signal_rate * average_stake",
                "self_funding": "trailing_21_session_exit_proceeds >= month_spend_target",
            },
        },
        "generated_at": moment.isoformat(),
        "signal_count": len(signals),
        "calendar_sessions": len(calendar),
        "sibling_slots": [row.get("slot") for row in occupied_slots(load_registry(root))],
        "book_a": book_a,
        "book_b": book_b,
        "comparison": comparison,
        "ops_doc": OPS_DOC,
        "registration_paths": {
            "book_a": REGISTRATION_A_PATH,
            "book_b": REGISTRATION_B_PATH,
        },
    }
    if persist:
        dest = store_path(root)
        dest.parent.mkdir(parents=True, exist_ok=True)
        write_json(dest, payload, compact=False)
        payload["path"] = str(dest)
    return payload


def _finding_summary(payload: dict[str, Any]) -> str:
    comp = payload.get("comparison") if isinstance(payload.get("comparison"), dict) else {}
    a = payload.get("book_a", {}).get("metrics", {})
    b = payload.get("book_b", {}).get("metrics", {})
    twr_d = comp.get("time_weighted_return_a_minus_b")
    cdr_d = comp.get("capital_days_return_a_minus_b")
    twr_s = f"{float(twr_d):.4g}" if twr_d is not None else "n/a"
    cdr_s = f"{float(cdr_d):.4g}" if cdr_d is not None else "n/a"
    return (
        f"signals {payload.get('signal_count')} "
        f"A taken {payload.get('book_a', {}).get('trades_taken')} "
        f"B taken {payload.get('book_b', {}).get('trades_taken')} "
        f"TWR A {a.get('time_weighted_return')} B {b.get('time_weighted_return')} "
        f"ΔTWR {twr_s} ΔCDR {cdr_s} "
        f"idle A {a.get('idle_cash_share')} B {b.get('idle_cash_share')}. "
        "Observe-only cash-limited FTL pair; influences_live false."
    )


def findings_for_store(
    repo_root: Path,
    *,
    now: datetime | None = None,
    persist: bool = True,
) -> list[dict[str, Any]]:
    root = Path(repo_root)
    moment = now or _utcnow()
    try:
        registry = load_registry(root)
        occupied = occupied_slots(registry)
        if occupied and not all(
            row.get("pair_id") == PAIR_ID
            or row.get("registration_id") in {REGISTRATION_A, REGISTRATION_B}
            for row in occupied
        ):
            held = ", ".join(
                f"slot {row.get('slot')}={row.get('registration_id')}" for row in occupied
            )
            return [
                {
                    "severity": "warn",
                    "category": "research",
                    "title": TITLE_SLOTS_BUSY,
                    "summary": f"Cannot start cash-limited FTL pair: {held}.",
                    "auto_fixable": False,
                }
            ]
        payload = refresh_cash_limited_ftl_siblings(
            repo_root=root, now=moment, persist=persist, register_if_empty=True
        )
    except SiblingSlotsOccupied as exc:
        return [
            {
                "severity": "warn",
                "category": "research",
                "title": TITLE_SLOTS_BUSY,
                "summary": str(exc),
                "auto_fixable": False,
            }
        ]
    except (OSError, ValueError, TypeError, KeyError, FileNotFoundError) as exc:
        return [
            {
                "severity": "warn",
                "category": "research",
                "title": TITLE_FAILED,
                "summary": str(exc),
                "auto_fixable": False,
            }
        ]
    return [
        {
            "severity": "info",
            "category": "research",
            "title": TITLE_REFRESHED,
            "summary": _finding_summary(payload),
            "auto_fixable": False,
        }
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Observe-only cash-limited FTL sibling pair for the strategy book."
    )
    parser.add_argument("--repo-root", type=Path, default=Path())
    parser.add_argument("--no-write", action="store_true", help="Do not write stores")
    parser.add_argument("--json", action="store_true", help="Print full JSON payload")
    args = parser.parse_args(argv)
    root = Path(args.repo_root)
    registry = load_registry(root)
    try:
        assert_slots_available(registry, needed=0)
    except SiblingSlotsOccupied as exc:
        print(json.dumps({"error": str(exc), "occupied": occupied_slots(registry)}, indent=2))
        return 1
    payload = refresh_cash_limited_ftl_siblings(
        repo_root=root, persist=not args.no_write, register_if_empty=not args.no_write
    )
    if args.json:
        print(json.dumps(payload, indent=2, default=str))
    else:
        print(json.dumps({"comparison": payload.get("comparison"), "metrics": {
            "a": payload.get("book_a", {}).get("metrics"),
            "b": payload.get("book_b", {}).get("metrics"),
        }}, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
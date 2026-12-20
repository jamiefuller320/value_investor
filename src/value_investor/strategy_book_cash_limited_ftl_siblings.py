"""Cash-limited sibling pair: primary FTL vs ladder_no_deadline (observe-only).

Two sealed siblings registered in ``strategy_book_sibling_slots.json`` that take
every forward primary buy signal, size with available cash, and differ only on
whether session-63 fail-to-launch exits fire. ``influences_live`` is false.

See ``docs/ops/strategy-book-cash-limited-ftl-siblings.md``.
"""

from __future__ import annotations

import argparse
import json
import statistics
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from value_investor.storage import read_json, write_json
from value_investor.strategy_book_memo_ranking_shadow import collect_candidates
from value_investor import strategy_book_observe as ob
from value_investor.strategy_book_forward import (
    _head_commit,
    _load_forward_specs,
    _read_log,
)
from value_investor.strategy_book_observe import (
    COLUMN_LADDER,
    COLUMN_PRIMARY,
    capital_days_return,
    options_for,
)
from value_investor.strategy_book_rules import GATE_LOG_NAME, forward_start_date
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
OPENING_RATE_ANCHOR = date(2026, 11, 10)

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

_MIN_STAKE_RATIONALE: str = ""


def minimum_stake_units() -> tuple[float, str]:
    """Fair-cost-derived minimum stake (no per-order fixed fee in the model)."""
    from value_investor.market_trading_costs import MARKET_TRADING_COSTS

    max_buy = max(cost.buy_pct for cost in MARKET_TRADING_COSTS.values())
    rationale = (
        "Fair costs (`market_trading_costs.MarketTradingCosts`) are proportional "
        "only: each side charges `buy_pct` / `sell_pct` of notional with no fixed "
        "£/$ per order. The stop rule 'per-order fixed cost ≤ 0.5% of stake' therefore "
        f"holds for every positive stake (largest one-side rate ≈ {max_buy:.6f}). "
        "Minimum tracked stake is 1 unit so cash splits remain numerically stable."
    )
    return 1.0, rationale


MIN_STAKE_UNITS, _MIN_STAKE_RATIONALE = minimum_stake_units()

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


def _rank_key(
    row: dict[str, Any],
    episode_map: dict[tuple[str, str, str], dict[str, Any]] | None = None,
) -> tuple:
    fill = _iso(row.get("fill_session"))
    market = str(row.get("market") or "")
    ticker = str(row.get("ticker") or "")
    session = _iso(row.get("session"))
    episode = (episode_map or {}).get((market, ticker, session))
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
        if not session:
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
        entry_day = _parse_day(fill)
        if entry_day < not_before:
            continue
        row = dict(row)
        row["fill_session"] = fill
        rows.append(row)
    rows.sort(key=lambda r: _rank_key(r, episode_map))
    return rows


def _weekday_sessions_between(start: date, end: date) -> list[date]:
    if end < start:
        return []
    days: list[date] = []
    cursor = start
    while cursor <= end:
        if cursor.weekday() < 5:
            days.append(cursor)
        cursor += timedelta(days=1)
    return days


def _trailing_signal_rate_at_session(
    signals_by_day: dict[str, int],
    session: date,
    *,
    earliest: date,
) -> float:
    """Mean fills per session over up to ``TRAILING_SIGNAL_SESSIONS`` weekdays before ``session``."""
    window: list[date] = []
    cursor = session
    while len(window) < TRAILING_SIGNAL_SESSIONS:
        cursor -= timedelta(days=1)
        if cursor < earliest:
            break
        if cursor.weekday() < 5:
            window.append(cursor)
    window.reverse()
    if not window:
        return 0.0
    count = sum(signals_by_day.get(day.isoformat(), 0) for day in window)
    return count / len(window)


def opening_rate_design(
    signals_by_day: dict[str, int],
    *,
    anchor: date,
    cold_start: date,
) -> dict[str, Any]:
    """Sizing-only seed from v0 forward fills before cold start (no marks / P&L)."""
    history = _weekday_sessions_between(anchor, cold_start - timedelta(days=1))
    fill_count = sum(signals_by_day.get(day.isoformat(), 0) for day in history)
    seeded_rate = _trailing_signal_rate_at_session(
        signals_by_day, cold_start, earliest=anchor
    )
    return {
        "source": "v0_forward_fill_history",
        "anchor_session": anchor.isoformat(),
        "before_cold_start_only": True,
        "purpose": "sizing_parameter_no_pnl_or_marks_carried_over",
        "fill_count_since_anchor": fill_count,
        "seeded_rate_at_cold_start": seeded_rate,
        "trailing_sessions": TRAILING_SIGNAL_SESSIONS,
        "opening_stake_guess_units": STAKE_UNITS,
        "opening_cash_formula": "seeded_rate_at_cold_start * opening_stake_guess_units * 21",
    }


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


def _build_forward_names(
    specs: list[ob.NameSpec], options: ob.WalkOptions
) -> tuple[list[ob._Name], dict[str, ob._Name]]:
    built: list[ob._Name] = []
    for spec in specs:
        downloads = ob._downloads_of(spec)
        book = ob.PriceBook(downloads)
        refusal = ob.series_refusal(book.calendar) if book.calendar else "no_chart"
        built.append(ob._Name(spec=spec, prices=book, refusal=refusal))
    names = ob._Book(built, options)
    ob._link_siblings(names)
    by_key = {f"{item.spec.market}:{item.spec.ticker}": item for item in names}
    return list(names), by_key


def _load_forward_context(
    paths: Any,
    moment: datetime,
    cold_start: date,
) -> dict[str, Any]:
    decision = moment.date()
    start = forward_start_date(paths.registration, decision=decision)
    commit = _head_commit(paths.root)
    options = options_for("forward")
    options.entry_not_before = start
    options.scoring_date = decision
    options.data_commit = commit
    options.boards = False
    options.include_controls = False
    log_rows = _read_log(paths.data / GATE_LOG_NAME)
    loaded = _load_forward_specs(
        paths,
        start=start,
        now=moment,
        commit=commit,
        log_rows=log_rows,
    )
    entry_floor = max(cold_start, start)
    names, _ = _build_forward_names(loaded["specs"], options)
    calendar = sorted(
        {day for name in names for day in name.prices.calendar if day >= entry_floor}
    )
    if not calendar:
        calendar = [entry_floor]
    return {
        "specs": loaded["specs"],
        "options": options,
        "calendar": calendar,
        "entry_floor": entry_floor,
        "scoring_date": decision,
        "errors": list(loaded.get("errors") or []),
    }


def _mark_to_market(
    cash: float,
    names: list[ob._Name],
    managed: set[int],
    session: date,
) -> float:
    nav = float(cash)
    for name in names:
        if not name.open_positions:
            continue
        download = name.prices.download_for(session)
        if download is None:
            nav += sum(
                pos.stake for pos in name.open_positions if id(pos) in managed
            )
            continue
        close = download.close(session)
        for position in name.open_positions:
            if id(position) not in managed:
                continue
            if close is None:
                nav += position.stake
                continue
            entry_px = download.close(position.fill_session)
            if entry_px is None or entry_px <= 0:
                entry_px = position.entry_first_seen
            nav += position.stake * (
                1.0 + ob._fair(float(entry_px), float(close), position.market)
            )
    return nav


def _settle_closes(
    *,
    names: list[ob._Name],
    managed: set[int],
    settled: set[int],
    session: date,
    cash: float,
    exit_proceeds_by_day: dict[str, float],
    closed_episodes: list[dict[str, Any]],
    exit_column: str,
) -> float:
    for name in names:
        for position in name.positions:
            if id(position) not in managed or id(position) in settled:
                continue
            if position.status != "closed" or position.exit_session is None:
                continue
            if position.exit_session > session:
                continue
            ret = float(position.fair_cost_return or 0.0)
            proceeds = float(position.stake) * (1.0 + ret)
            cash += proceeds
            day_key = session.isoformat()
            exit_proceeds_by_day[day_key] = exit_proceeds_by_day.get(day_key, 0.0) + proceeds
            settled.add(id(position))
            held = max((position.exit_session - position.fill_session).days, 1)
            closed_episodes.append(
                {
                    "stake": position.stake,
                    "capital_return": position.capital_return
                    if position.capital_return is not None
                    else ret,
                    "held_calendar_days": held,
                    "market": position.market,
                    "ticker": position.ticker,
                    "signal_session": position.signal_session.isoformat(),
                    "fill_session": position.fill_session.isoformat(),
                    "exit_session": position.exit_session.isoformat(),
                    "column": exit_column,
                }
            )
    return cash


def simulate_cash_book(
    *,
    names: list[ob._Name],
    name_by_key: dict[str, ob._Name],
    calendar: list[date],
    calendar_text: list[str],
    options: ob.WalkOptions,
    signals: list[dict[str, Any]],
    cold_start: date,
    exit_column: str,
    signal_rate_by_day: dict[str, int],
    scoring_date: date,
    min_stake: float,
) -> dict[str, Any]:
    """Forward cash book: session exits from the walker, daily fair-cost marks."""
    by_fill: dict[str, list[dict[str, Any]]] = defaultdict(list)
    signals_by_day: dict[str, int] = defaultdict(int)
    for row in signals:
        fill = _iso(row.get("fill_session"))
        if not fill:
            continue
        by_fill[fill].append(row)
    for day, count in signal_rate_by_day.items():
        signals_by_day[day] = count

    stake_guess = STAKE_UNITS
    rate_earliest = OPENING_RATE_ANCHOR
    cash = 0.0
    deposits: list[dict[str, Any]] = []
    deposit_flows: dict[str, float] = {}
    deposits_stopped = False
    month_starts = _month_start_sessions(calendar_text)
    month_start_index = 0

    managed: set[int] = set()
    settled: set[int] = set()
    skipped: list[dict[str, Any]] = []
    taken: list[dict[str, Any]] = []
    closed_episodes: list[dict[str, Any]] = []
    nav_path: list[float] = []
    cash_path: list[float] = []
    stake_path: list[float] = []
    exit_proceeds_by_day: dict[str, float] = defaultdict(float)
    opening_applied = False

    for index, session in enumerate(calendar):
        session_text = session.isoformat()
        if session >= cold_start and not opening_applied:
            rate = _trailing_signal_rate_at_session(
                signals_by_day, session, earliest=rate_earliest
            )
            avg_stake = statistics.fmean(stake_path) if stake_path else stake_guess
            opening_cash = rate * avg_stake * SESSIONS_PER_MONTH
            cash = opening_cash
            deposits.append(
                {
                    "session": session_text,
                    "amount": opening_cash,
                    "kind": "opening_one_month_expected_spend",
                    "trailing_signal_rate": rate,
                    "average_stake": avg_stake,
                    "opening_stake_guess_units": stake_guess,
                    "rate_anchor_session": rate_earliest.isoformat(),
                }
            )
            deposit_flows[session_text] = opening_cash
            opening_applied = True

        while month_start_index < len(month_starts) and month_starts[month_start_index] == index:
            month_day = calendar_text[index]
            if _parse_day(month_day) >= cold_start and opening_applied and not deposits_stopped:
                rate = _trailing_signal_rate_at_session(
                    signals_by_day, session, earliest=rate_earliest
                )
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
                trailing_days = calendar_text[trailing_start:index]
                exit_sum = sum(exit_proceeds_by_day.get(d, 0.0) for d in trailing_days)
                if month_start_index > 0 and exit_sum >= month_spend and month_spend > 0:
                    deposits_stopped = True
            month_start_index += 1

        for name in names:
            if not name.open_positions and not name.pendings:
                continue
            if not name.prices.has_session(session):
                continue
            ob._consume_observations(name, session, options)
            ob._fill_exits(name, session, names)
            ob._step_positions(name, session, options, names)

        cash = _settle_closes(
            names=names,
            managed=managed,
            settled=settled,
            session=session,
            cash=cash,
            exit_proceeds_by_day=exit_proceeds_by_day,
            closed_episodes=closed_episodes,
            exit_column=exit_column,
        )

        holding = [name for name in names if name.open_positions]
        share, open_count = ob._recovery_share(holding)
        blocked = bool(
            share is not None
            and open_count >= ob.RECOVERY_SHARE_MIN_OPEN
            and share >= ob.RECOVERY_SHARE_LINE
        )

        if session >= cold_start and not blocked:
            rate = _trailing_signal_rate_at_session(
                signals_by_day, session, earliest=rate_earliest
            )
            daily_cap = DAILY_SPEND_CAP_SHARE * cash if cash > 0 else 0.0
            day_spend = 0.0
            for row in by_fill.get(session_text, []):
                market = str(row.get("market") or "")
                ticker = str(row.get("ticker") or "")
                signal_text = _iso(row.get("session"))
                signal_day = _parse_day(signal_text)
                name = name_by_key.get(f"{market}:{ticker}")
                if name is None or name.refusal:
                    skipped.append(
                        {
                            "market": market,
                            "ticker": ticker,
                            "signal_session": signal_text,
                            "fill_session": session_text,
                            "reason": "no_chart",
                        }
                    )
                    continue
                if ob._book_busy(name, exit_column):
                    skipped.append(
                        {
                            "market": market,
                            "ticker": ticker,
                            "signal_session": signal_text,
                            "fill_session": session_text,
                            "reason": "already_open",
                        }
                    )
                    continue
                download = name.prices.download_for(session)
                if download is None:
                    skipped.append(
                        {
                            "market": market,
                            "ticker": ticker,
                            "signal_session": signal_text,
                            "fill_session": session_text,
                            "reason": "no_bar",
                        }
                    )
                    continue
                close = download.close(session)
                if close is None:
                    skipped.append(
                        {
                            "market": market,
                            "ticker": ticker,
                            "signal_session": signal_text,
                            "fill_session": session_text,
                            "reason": "no_close",
                        }
                    )
                    continue
                memo = None
                if options.apply_memo and exit_column in (
                    COLUMN_PRIMARY,
                    ob.COLUMN_DECLINE_SHADOW,
                    ob.COLUMN_SECTOR_SHADOW,
                ):
                    outcome, memo = ob._memo_outcome(name.spec, session)
                    if outcome != "ok":
                        skipped.append(
                            {
                                "market": market,
                                "ticker": ticker,
                                "signal_session": signal_text,
                                "fill_session": session_text,
                                "reason": outcome,
                            }
                        )
                        continue
                elif options.apply_memo:
                    outcome, memo = ob._memo_outcome(name.spec, session)
                    if outcome != "ok":
                        memo = None

                target_stake = (
                    cash / (rate * STAKE_DIVISOR_SESSIONS)
                    if rate > 0 and cash > 0
                    else min_stake
                )
                stake = min(float(target_stake), cash)
                if day_spend + stake > daily_cap:
                    if daily_cap <= day_spend:
                        skipped.append(
                            {
                                "market": market,
                                "ticker": ticker,
                                "signal_session": signal_text,
                                "fill_session": session_text,
                                "reason": "daily_spend_cap",
                            }
                        )
                        continue
                    stake = max(daily_cap - day_spend, 0.0)
                if stake < min_stake:
                    skipped.append(
                        {
                            "market": market,
                            "ticker": ticker,
                            "signal_session": signal_text,
                            "fill_session": session_text,
                            "reason": "below_minimum_stake"
                            if stake > 0
                            else "insufficient_cash",
                        }
                    )
                    continue

                position = ob._open_position_record(
                    name,
                    column=exit_column,
                    signal_session=signal_day,
                    fill_session=session,
                    entry_px=float(close),
                    download=download,
                    options=options,
                    memo=memo,
                    names=names,
                )
                position.stake = stake
                name.positions.append(position)
                name.open_positions.append(position)
                managed.add(id(position))
                cash -= stake
                day_spend += stake
                stake_path.append(stake)
                taken.append(
                    {
                        "market": market,
                        "ticker": ticker,
                        "signal_session": signal_text,
                        "fill_session": session_text,
                        "stake": stake,
                        "status": "open",
                    }
                )

        end_nav = _mark_to_market(cash, names, managed, session)
        nav_path.append(end_nav)
        cash_path.append(cash / end_nav if end_nav > 0 else 1.0)

    episodes_for_cdr = list(closed_episodes)
    for name in names:
        for position in name.open_positions:
            if id(position) not in managed:
                continue
            download = name.prices.download_for(scoring_date)
            mark_ret = None
            if download is not None:
                entry_px = download.close(position.fill_session)
                close = download.close(scoring_date)
                if entry_px and close:
                    mark_ret = ob._fair(float(entry_px), float(close), position.market)
            if mark_ret is None:
                mark_ret = position.capital_return or position.fair_cost_return
            if mark_ret is None:
                mark_ret = 0.0
            held = max((scoring_date - position.fill_session).days, 1)
            episodes_for_cdr.append(
                {
                    "stake": position.stake,
                    "capital_return": mark_ret,
                    "held_calendar_days": held,
                    "market": position.market,
                    "ticker": position.ticker,
                    "signal_session": position.signal_session.isoformat(),
                    "fill_session": position.fill_session.isoformat(),
                    "exit_session": scoring_date.isoformat(),
                    "column": exit_column,
                }
            )

    span_days = 1
    if len(calendar) >= 2:
        span_days = max((calendar[-1] - calendar[0]).days, 1)
    twr = _time_weighted_return(calendar_text, nav_path, deposit_flows)
    idle_share = statistics.fmean([1.0 - share for share in cash_path]) if cash_path else None
    avg_stake = statistics.fmean(stake_path) if stake_path else None
    return {
        "exit_column": exit_column,
        "registration_id": REGISTRATION_A if exit_column == COLUMN_PRIMARY else REGISTRATION_B,
        "trades_taken": len(taken),
        "trades_skipped": len(skipped),
        "skipped": skipped,
        "taken": taken,
        "open_managed": sum(
            1
            for name in names
            for pos in name.open_positions
            if id(pos) in managed
        ),
        "deposits": deposits,
        "deposits_stopped": deposits_stopped,
        "metrics": {
            "time_weighted_return": twr,
            "time_weighted_return_annualised": _annualise_simple(twr, span_days),
            "capital_days_return": capital_days_return(episodes_for_cdr),
            "idle_cash_share": idle_share,
            "average_stake": avg_stake,
            "end_nav": nav_path[-1] if nav_path else cash,
            "end_cash": cash,
            "min_stake_units": min_stake,
        },
    }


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
    rank_map: dict[tuple[str, str, str], dict[str, Any]] = {}
    for episode in episodes:
        if isinstance(episode, dict) and episode.get("column") == COLUMN_PRIMARY:
            rank_map[_episode_key(episode)] = episode
    events = list(observe.get("events") or [])
    roster = list(status.get("candidates") or [])
    signals = buy_signals(
        events,
        episodes,
        roster,
        episode_map=rank_map,
        not_before=COLD_START_DATE,
    )
    rate_signals = buy_signals(
        events,
        episodes,
        roster,
        episode_map=rank_map,
        not_before=date(2000, 1, 1),
    )
    signals_by_day_all: dict[str, int] = defaultdict(int)
    for row in rate_signals:
        fill = _iso(row.get("fill_session"))
        if fill:
            signals_by_day_all[fill] += 1

    forward_ctx = _load_forward_context(paths, moment, COLD_START_DATE)
    calendar_dates = list(forward_ctx["calendar"])
    calendar_text = [day.isoformat() for day in calendar_dates]
    options = forward_ctx["options"]
    min_stake, min_rationale = minimum_stake_units()
    opening_design = opening_rate_design(
        dict(signals_by_day_all),
        anchor=OPENING_RATE_ANCHOR,
        cold_start=COLD_START_DATE,
    )

    names_a, by_key_a = _build_forward_names(forward_ctx["specs"], options)
    book_a = simulate_cash_book(
        names=names_a,
        name_by_key=by_key_a,
        calendar=calendar_dates,
        calendar_text=calendar_text,
        options=options,
        signals=signals,
        cold_start=COLD_START_DATE,
        exit_column=COLUMN_PRIMARY,
        signal_rate_by_day=dict(signals_by_day_all),
        scoring_date=forward_ctx["scoring_date"],
        min_stake=min_stake,
    )
    names_b, by_key_b = _build_forward_names(forward_ctx["specs"], options)
    book_b = simulate_cash_book(
        names=names_b,
        name_by_key=by_key_b,
        calendar=calendar_dates,
        calendar_text=calendar_text,
        options=options,
        signals=signals,
        cold_start=COLD_START_DATE,
        exit_column=COLUMN_LADDER,
        signal_rate_by_day=dict(signals_by_day_all),
        scoring_date=forward_ctx["scoring_date"],
        min_stake=min_stake,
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
        "design": {
            "opening_rate_seed": opening_design,
        },
        "sizing": {
            "stake_formula": "available_cash / (trailing_60_session_mean_signals * 21)",
            "daily_spend_cap_share": DAILY_SPEND_CAP_SHARE,
            "min_stake_units": min_stake,
            "min_stake_rationale": min_rationale,
            "marking": "daily_fair_cost_from_committed_charts",
            "exits": "forward_session_step_primary_vs_step_ladder",
            "rank_order": "signal_session fill_session, signal_rank, composite_score, market, ticker",
            "pseudo_deposit": {
                "opening": "one_month = trailing_signal_rate * average_stake * 21",
                "monthly_credit": "trailing_signal_rate * average_stake",
                "self_funding": "trailing_21_session_exit_proceeds >= month_spend_target",
            },
        },
        "generated_at": moment.isoformat(),
        "signal_count": len(signals),
        "calendar_sessions": len(calendar_dates),
        "forward_load_errors": forward_ctx.get("errors"),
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
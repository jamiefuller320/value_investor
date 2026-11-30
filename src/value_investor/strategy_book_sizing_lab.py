"""Sizing lab: dynamic position sizing and idle cash in a tracker (exploratory).

The slot-count lab (2026-11-30) found that wider books lose return partly to idle
cash and partly because the extra trades, which arrive in bursts, earn less. This
lab asks the owner's follow-up: instead of a fixed slot count, size each trade at
most a share of the book and at most a share of the cash still free (so later
trades in a burst are smaller), skip trades below a minimum, and hold idle cash in
a tracker so it is not idle. Rules and the choice rule are fixed here before the
first run.

The tracker is an equal-weight index of the walked names (S&P 500 and S&P 400
members on each day), from the same adjusted closes the book uses, with an annual
fee and a cost on each switch into or out of it. The rehearsal has no index series
of its own. Only summary figures of the index are committed, never the series.

Both US windows were already read, so this is design input for the strategy book
version review, not evidence. It seals nothing and does not change the book.
"""

from __future__ import annotations

import random
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

import numpy as np

from value_investor import strategy_book_ranking_lab as ranking
from value_investor.strategy_book_rules import (
    CAPITAL_YEAR_DAYS,
    SLOT_BOOK_RANDOM_SEED,
    SLOT_COUNT,
    SLOT_RANDOM_ORDERS,
)

LAB_ID = "strategy-book-sizing-lab-v0"
LAB_STORE_NAME = "strategy_book_sizing_lab.json"

TRACKER_ANNUAL_FEE = 0.001
TRACKER_SWITCH_COST = 0.001
INDEX_MIN_NAMES = 50
NAME_RETURN_FLOOR = -0.5
NAME_RETURN_CAP = 1.0
BASE_COLUMN = "slots20"


@dataclass(frozen=True)
class SizingRule:
    """One sizing variant. ``slots`` set: NAV ÷ slots per trade, at most ``slots`` open.

    ``slots`` unset: each trade is the smaller of ``max_book`` × NAV and ``max_cash`` ×
    the cash still free, and a trade below ``min_book`` × NAV is skipped.
    """

    column: str
    slots: int | None = None
    max_book: float | None = None
    max_cash: float | None = None
    min_book: float | None = None
    tracker: bool = False
    note: str = ""

    def describe(self) -> dict[str, Any]:
        return {
            "column": self.column,
            "slots": self.slots,
            "max_share_of_book": self.max_book,
            "max_share_of_free_cash": self.max_cash,
            "min_share_of_book": self.min_book,
            "idle_cash_in_tracker": self.tracker,
            "note": self.note,
        }


def _pair(column: str, **kwargs: Any) -> tuple[SizingRule, SizingRule]:
    note = kwargs.pop("note")
    return (
        SizingRule(column, note=note, **kwargs),
        SizingRule(
            f"{column}_tracker", tracker=True, note=f"{note}; idle cash in the tracker", **kwargs
        ),
    )


SIZING_RULES: tuple[SizingRule, ...] = (
    *_pair(
        BASE_COLUMN,
        slots=SLOT_COUNT,
        note="Registered book: 20 slots, the book's value / 20 a trade",
    ),
    *_pair("slots60", slots=60, note="60 slots, the book's value / 60 a trade"),
    *_pair(
        "dyn5_25",
        max_book=0.05,
        max_cash=0.25,
        min_book=0.01,
        note="At most 5% of the book and 25% of free cash a trade, at least 1% of the book",
    ),
    *_pair(
        "dyn5_10",
        max_book=0.05,
        max_cash=0.10,
        min_book=0.01,
        note="At most 5% of the book and 10% of free cash a trade, at least 1% of the book",
    ),
    *_pair(
        "dyn3_25",
        max_book=0.03,
        max_cash=0.25,
        min_book=0.01,
        note="At most 3% of the book and 25% of free cash a trade, at least 1% of the book",
    ),
)


# --- Equal-weight tracker --------------------------------------------------------------------


def _member_mask(ords: np.ndarray, spans: Iterable[tuple[date, date]] | None) -> np.ndarray:
    if spans is None:
        return np.ones(len(ords), dtype=bool)
    mask = np.zeros(len(ords), dtype=bool)
    for first, last in spans:
        mask |= (ords >= first.toordinal()) & (ords <= last.toordinal())
    return mask


class IndexAccumulator:
    """Sums each walked name's daily return on the days it was a member (equal weight).

    A day's return counts for a name when the name was a member of either universe on
    the prior session. A name in both universes counts once. Per-name daily returns
    are clipped to [``NAME_RETURN_FLOOR``, ``NAME_RETURN_CAP``] against bad bars.
    """

    def __init__(self, calendar: Sequence[date]):
        self.calendar = list(calendar)
        self._ords = np.fromiter((d.toordinal() for d in self.calendar), dtype=np.int64)
        self.sums = np.zeros(len(self.calendar))
        self.counts = np.zeros(len(self.calendar), dtype=np.int64)

    def add(self, specs: Iterable[Any]) -> None:
        by_ticker: dict[str, list[Any]] = defaultdict(list)
        for spec in specs:
            by_ticker[str(spec.ticker)].append(spec)
        for group in by_ticker.values():
            download = next((d for s in group for d in (s.downloads or [])), None)
            if download is None or len(download.sessions) < 2:
                continue
            ords = np.fromiter((d.toordinal() for d in download.sessions), dtype=np.int64)
            closes = np.asarray(download.closes, dtype=float)
            member = np.zeros(len(ords), dtype=bool)
            for spec in group:
                member |= _member_mask(ords, spec.universe)
            with np.errstate(divide="ignore", invalid="ignore"):
                rets = closes[1:] / closes[:-1] - 1.0
            ok = member[:-1] & np.isfinite(rets) & (closes[:-1] > 0)
            rets = np.clip(rets[ok], NAME_RETURN_FLOOR, NAME_RETURN_CAP)
            days = ords[1:][ok]
            where = np.searchsorted(self._ords, days)
            inside = (where < len(self._ords)) & (
                self._ords[np.minimum(where, len(self._ords) - 1)] == days
            )
            np.add.at(self.sums, where[inside], rets[inside])
            np.add.at(self.counts, where[inside], 1)

    def daily_returns(self) -> dict[str, float]:
        """ISO day → the tracker's return that day, after its fee. Thin days return 0."""
        fee = (1.0 - TRACKER_ANNUAL_FEE) ** (1.0 / 252) - 1.0
        out: dict[str, float] = {}
        for day, total, count in zip(self.calendar, self.sums, self.counts, strict=True):
            raw = float(total) / int(count) if count >= INDEX_MIN_NAMES else 0.0
            out[day.isoformat()] = (1.0 + raw) * (1.0 + fee) - 1.0
        return out


def tracker_board(tracker: Mapping[str, float], first: str, last: str) -> dict[str, Any]:
    """The tracker held alone over a window: what plain market replication earned."""
    days = sorted(d for d in tracker if first <= d <= last)
    if len(days) < 2:
        return {"annualised_return": None, "max_drawdown": None, "sessions": len(days)}
    nav, peak, max_dd = 1.0, 1.0, 0.0
    for day in days:
        nav *= 1.0 + tracker[day]
        peak = max(peak, nav)
        max_dd = min(max_dd, nav / peak - 1.0)
    span = max((datetime.fromisoformat(days[-1]) - datetime.fromisoformat(days[0])).days, 1)
    return {
        "annualised_return": nav ** (CAPITAL_YEAR_DAYS / span) - 1.0 if nav > 0 else None,
        "max_drawdown": max_dd,
        "sessions": len(days),
    }


# --- Book simulation ---------------------------------------------------------------------------


def simulate(
    episodes: Sequence[Mapping[str, Any]],
    order_key: Callable[[Mapping[str, Any]], Any],
    rule: SizingRule,
    tracker: Mapping[str, float] | None = None,
) -> dict[str, Any]:
    """The registered slot book with a sizing rule, and optionally idle cash in the tracker.

    With ``slots=20`` and no tracker it is the registered slot book
    (``strategy_book_ranking_lab.simulate``). As there, a position is carried at its
    final fair-cost return from the fill, so drawdowns are those of the book's own
    slot board.
    """
    rows = [e for e in episodes if e.get("fill_session")]
    empty = {
        "trades_taken": 0,
        "trades_skipped": 0,
        "skipped_below_minimum": 0,
        "annualised_return": None,
        "max_drawdown": None,
        "mean_positions": None,
        "mean_cash_share": None,
        "taken": [],
    }
    if not rows:
        return empty
    ordered = sorted(rows, key=order_key)
    events = {str(e["fill_session"]) for e in ordered} | {
        str(e["exit_session"]) for e in ordered if e.get("exit_session")
    }
    first, last = min(events), max(events)
    use_tracker = rule.tracker and tracker is not None
    days = sorted(events | ({d for d in tracker if first <= d <= last} if use_tracker else set()))
    due_by_day: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for episode in ordered:
        due_by_day[str(episode["fill_session"])].append(episode)
    switch = TRACKER_SWITCH_COST if use_tracker else 0.0
    cash = 1.0
    positions: list[dict[str, Any]] = []
    taken: list[Mapping[str, Any]] = []
    skipped = below = 0
    nav_path: list[float] = []
    positions_path: list[float] = []
    cash_path: list[float] = []
    for day in days:
        if use_tracker:
            cash *= 1.0 + float(tracker.get(day, 0.0))
        still = []
        for position in positions:
            if position["exit_session"] == day:
                cash += position["alloc"] * (1.0 + position["ret"]) * (1.0 - switch)
            else:
                still.append(position)
        positions = still
        nav = cash + sum(p["alloc"] * (1.0 + p["ret"]) for p in positions)
        for episode in due_by_day.get(day, []):
            if (rule.slots and len(positions) >= rule.slots) or cash <= 1e-12:
                skipped += 1
                continue
            ret = episode.get("fair_cost_return")
            if ret is None:
                skipped += 1
                continue
            if rule.slots:
                size = nav / rule.slots
            else:
                size = min(float(rule.max_book or 0.0) * nav, float(rule.max_cash or 0.0) * cash)
                if rule.min_book and size < rule.min_book * nav:
                    skipped += 1
                    below += 1
                    continue
            spend = min(size, cash)
            cash -= spend
            positions.append(
                {
                    "alloc": spend * (1.0 - switch),
                    "ret": float(ret),
                    "exit_session": str(episode.get("exit_session") or day),
                }
            )
            taken.append(episode)
        end_nav = cash + sum(p["alloc"] * (1.0 + p["ret"]) for p in positions)
        nav_path.append(end_nav)
        positions_path.append(float(len(positions)))
        cash_path.append(cash / end_nav if end_nav > 0 else 0.0)
    for position in positions:
        cash += position["alloc"] * (1.0 + position["ret"]) * (1.0 - switch)
    span = max((datetime.fromisoformat(days[-1]) - datetime.fromisoformat(days[0])).days, 1)
    peak, max_dd = 1.0, 0.0
    for value in nav_path:
        peak = max(peak, value)
        if peak:
            max_dd = min(max_dd, value / peak - 1.0)
    return {
        "trades_taken": len(taken),
        "trades_skipped": skipped,
        "skipped_below_minimum": below,
        "annualised_return": None if cash <= 0 else cash ** (CAPITAL_YEAR_DAYS / span) - 1.0,
        "max_drawdown": max_dd,
        "mean_positions": ranking._mean(positions_path),
        "mean_cash_share": ranking._mean(cash_path),
        "taken": taken,
    }


def random_order_returns(
    episodes: Sequence[Mapping[str, Any]],
    rule: SizingRule,
    tracker: Mapping[str, float] | None,
    seed: int,
) -> list[float]:
    values = []
    for offset in range(SLOT_RANDOM_ORDERS):
        rng = random.Random(seed + offset)
        draws = {id(e): rng.random() for e in sorted(episodes, key=ranking.registered_order)}

        def key(episode: Mapping[str, Any], _draws: dict[int, float] = draws) -> tuple[str, float]:
            return (str(episode["fill_session"]), _draws[id(episode)])

        result = simulate(episodes, key, rule, tracker)["annualised_return"]
        if result is not None:
            values.append(float(result))
    return values


# --- Boards ----------------------------------------------------------------------------------


def _column_board(
    episodes: Sequence[Mapping[str, Any]],
    rule: SizingRule,
    tracker: Mapping[str, float] | None,
    seed: int,
) -> dict[str, Any]:
    base = simulate(episodes, ranking.registered_order, rule, tracker)
    draws = random_order_returns(episodes, rule, tracker, seed)
    offered = base["trades_taken"] + base["trades_skipped"]
    return {
        "slot_book": {
            "annualised_return": base.get("annualised_return"),
            "max_drawdown": base.get("max_drawdown"),
            "trades_taken": base.get("trades_taken"),
            "trades_skipped": base.get("trades_skipped"),
            "skipped_below_minimum": base.get("skipped_below_minimum"),
            "skipped_share": None if not offered else base["trades_skipped"] / offered,
            "mean_positions": base.get("mean_positions"),
            "mean_cash_share": base.get("mean_cash_share"),
        },
        "random_orders": {
            "count": len(draws),
            "median": ranking._median(draws),
            "low": min(draws) if draws else None,
            "high": max(draws) if draws else None,
            "spread": (max(draws) - min(draws)) if draws else None,
        },
        "taken": ranking._set_stats(base["taken"]),
    }


def window_board(
    episodes: Sequence[Mapping[str, Any]],
    tracker: Mapping[str, float] | None,
    window: tuple[str, str],
    rules: Sequence[SizingRule] = SIZING_RULES,
    seed: int = SLOT_BOOK_RANDOM_SEED,
) -> dict[str, Any]:
    return {
        "all_signals": ranking._set_stats(episodes),
        "tracker_only": tracker_board(tracker or {}, *window),
        "columns": {rule.column: _column_board(episodes, rule, tracker, seed) for rule in rules},
    }


def lab_boards(
    episodes: Sequence[Mapping[str, Any]],
    tracker: Mapping[str, float] | None,
    windows: Mapping[str, tuple[str, str]],
    rules: Sequence[SizingRule] = SIZING_RULES,
) -> dict[str, Any]:
    ordered = sorted(episodes, key=lambda e: str(e.get("signal_session") or ""))

    def within(first: str, last: str) -> list[Mapping[str, Any]]:
        return [e for e in ordered if first <= str(e.get("signal_session") or "")[:10] <= last]

    out: dict[str, Any] = {}
    for name, (first, last) in windows.items():
        block: dict[str, Any] = {
            "signal_window": {"first": first, "last": last},
            "whole": window_board(within(first, last), tracker, (first, last), rules),
        }
        for label, (a, b) in zip(
            ("first_half", "second_half"), ranking.halves_of(first, last), strict=True
        ):
            block[label] = {
                "signal_window": {"first": a, "last": b},
                **window_board(within(a, b), tracker, (a, b), rules),
            }
        out[name] = block
    return out


def apply_choice_rule(boards: Mapping[str, Any]) -> dict[str, Any]:
    """Fixed before the lab first ran (owner, 2026-11-30).

    A column other than the registered book is eligible when, in every half of every
    window, its random-order median is above the registered book's, and in every
    whole window its random-order spread is no wider than the registered book's. The
    pick is the eligible column with the largest smaller-of-the-two whole-window gains
    in random-order median. No eligible column means no pick.
    """

    def orders(section: Mapping[str, Any], column: str) -> Mapping[str, Any]:
        return (((section.get("columns") or {}).get(column) or {}).get("random_orders")) or {}

    columns: list[str] = []
    for block in boards.values():
        for column in (block.get("whole") or {}).get("columns") or {}:
            if column != BASE_COLUMN and column not in columns:
                columns.append(column)
    failed: dict[str, list[str]] = {}
    eligible: list[tuple[float, str]] = []
    for column in columns:
        reasons: list[str] = []
        gains: list[float] = []
        for name, block in boards.items():
            for label in ("first_half", "second_half"):
                half = block.get(label) or {}
                base, mine = (
                    orders(half, BASE_COLUMN).get("median"),
                    orders(half, column).get("median"),
                )
                if base is None or mine is None or mine <= base:
                    reasons.append(f"not_above_registered_{name}_{label}")
            whole = block.get("whole") or {}
            base_w, mine_w = orders(whole, BASE_COLUMN), orders(whole, column)
            if (
                base_w.get("spread") is None
                or mine_w.get("spread") is None
                or mine_w["spread"] > base_w["spread"]
            ):
                reasons.append(f"spread_wider_{name}")
            if base_w.get("median") is not None and mine_w.get("median") is not None:
                gains.append(float(mine_w["median"]) - float(base_w["median"]))
        if not reasons and len(gains) == len(boards):
            eligible.append((min(gains), column))
        else:
            failed[column] = reasons or ["gain_missing"]
    eligible.sort(key=lambda item: (-item[0], item[1]))
    return {
        "eligible": [column for _gain, column in eligible],
        "pick": eligible[0][1] if eligible else None,
        "failed": failed,
    }

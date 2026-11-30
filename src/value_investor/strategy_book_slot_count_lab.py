"""Slot-count lab: how many slots the strategy book should hold (exploratory).

The registered book holds 20 slots. In the US rehearsal about 70% of primary signals
were skipped for want of a slot and the book's return matched its random-order
median, so which signals got in was close to luck. On the whole Trading 212 buy tier
that share would be larger. This lab replays the slot book on the primary's own
mature episodes at a few slot counts fixed here before the first run, and reports,
per count, the return under the registered order, the spread of returns across
random orders (how much the outcome depends on which signals happened to get in),
occupancy and idle cash. The two L723 / L691 slot rules from the ranking lab are
reported beside each count as context; they are not part of the choice rule.

Both US windows were already read, so this is design input for the strategy book
version review, not evidence. It seals nothing and does not change the book.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from value_investor import strategy_book_ranking_lab as ranking
from value_investor.strategy_book_rules import SLOT_BOOK_RANDOM_SEED, SLOT_COUNT

LAB_ID = "strategy-book-slot-count-lab-v0"
LAB_STORE_NAME = "strategy_book_slot_count_lab.json"

SLOT_COUNTS: tuple[int, ...] = (SLOT_COUNT, 40, 60, 100, 150)
# A wider book may give up at most this much random-order median return a year.
RETURN_TOLERANCE = 0.005
# ...and must cut the random-order spread to at most this share of the 20-slot spread.
SPREAD_SHARE = 0.5
CONTEXT_RULES: tuple[str, ...] = ("rank_lo252", "skip_lo252")


def _rule(column: str) -> ranking.RankRule:
    return next(rule for rule in ranking.RANK_RULES if rule.column == column)


def _count_board(
    episodes: Sequence[Mapping[str, Any]],
    scores: Mapping[tuple[str, str, str], Mapping[str, float | None]],
    slot_count: int,
    seed: int,
) -> dict[str, Any]:
    base = ranking.simulate(episodes, ranking.registered_order, slot_count)
    draws = ranking.random_order_returns(episodes, seed, slot_count)
    offered = base["trades_taken"] + base["trades_skipped"]
    board: dict[str, Any] = {
        "slot_count": slot_count,
        "slot_book": {
            "annualised_return": base.get("annualised_return"),
            "max_drawdown": base.get("max_drawdown"),
            "trades_taken": base.get("trades_taken"),
            "trades_skipped": base.get("trades_skipped"),
            "skipped_share": None if not offered else base["trades_skipped"] / offered,
            "mean_positions": base.get("mean_positions"),
            "mean_cash_share": base.get("mean_cash_share"),
            "contested_sessions": base.get("contested_sessions"),
            "fill_sessions": base.get("fill_sessions"),
        },
        "random_orders": {
            "count": len(draws),
            "median": ranking._median(draws),
            "low": min(draws) if draws else None,
            "high": max(draws) if draws else None,
            "spread": (max(draws) - min(draws)) if draws else None,
        },
        "taken": ranking._set_stats(base["taken"]),
        "rules": {},
    }
    for column in CONTEXT_RULES:
        rule = _rule(column)
        keep, _drop = ranking.kept(rule, episodes, scores)
        result = ranking.simulate(keep, ranking.rule_order(rule, scores), slot_count)
        mine, theirs = result.get("annualised_return"), base.get("annualised_return")
        board["rules"][column] = {
            "annualised_return": mine,
            "annualised_vs_registered": None if mine is None or theirs is None else mine - theirs,
        }
    return board


def window_board(
    episodes: Sequence[Mapping[str, Any]],
    scores: Mapping[tuple[str, str, str], Mapping[str, float | None]],
    counts: Sequence[int] = SLOT_COUNTS,
    seed: int = SLOT_BOOK_RANDOM_SEED,
) -> dict[str, Any]:
    return {
        "all_signals": ranking._set_stats(episodes),
        "counts": {str(n): _count_board(episodes, scores, n, seed) for n in counts},
    }


def lab_boards(
    episodes: Sequence[Mapping[str, Any]],
    windows: Mapping[str, tuple[str, str]],
    counts: Sequence[int] = SLOT_COUNTS,
) -> dict[str, Any]:
    """Boards for each named window and its two calendar halves (as the ranking lab)."""
    ordered = sorted(episodes, key=lambda e: str(e.get("signal_session") or ""))
    scores = ranking.point_in_time_scores(ordered)

    def within(first: str, last: str) -> list[Mapping[str, Any]]:
        return [e for e in ordered if first <= str(e.get("signal_session") or "")[:10] <= last]

    out: dict[str, Any] = {}
    for name, (first, last) in windows.items():
        block: dict[str, Any] = {
            "signal_window": {"first": first, "last": last},
            "whole": window_board(within(first, last), scores, counts),
        }
        for label, (a, b) in zip(
            ("first_half", "second_half"), ranking.halves_of(first, last), strict=True
        ):
            block[label] = {
                "signal_window": {"first": a, "last": b},
                **window_board(within(a, b), scores, counts),
            }
        out[name] = block
    return out


def apply_choice_rule(boards: Mapping[str, Any]) -> dict[str, Any]:
    """Fixed before the lab first ran (owner, 2026-11-29).

    A count above 20 is eligible when, in every half of every window, its random-order
    median is no more than ``RETURN_TOLERANCE`` below the 20-slot random-order median,
    and in every whole window its random-order spread is at most ``SPREAD_SHARE`` of the
    20-slot spread. The pick is the smallest eligible count: the least arbitrary book
    that gives up no return, at the lowest standing data and memo load. No eligible
    count means no pick.
    """
    base_key = str(SLOT_COUNT)
    columns: list[str] = []
    for block in boards.values():
        for key in (block.get("whole") or {}).get("counts") or {}:
            if key != base_key and key not in columns:
                columns.append(key)
    failed: dict[str, list[str]] = {}
    eligible: list[int] = []

    def orders(section: Mapping[str, Any], key: str) -> Mapping[str, Any]:
        return (((section.get("counts") or {}).get(key) or {}).get("random_orders")) or {}

    for key in columns:
        reasons: list[str] = []
        for name, block in boards.items():
            for label in ("first_half", "second_half"):
                half = block.get(label) or {}
                base, mine = orders(half, base_key).get("median"), orders(half, key).get("median")
                if base is None or mine is None or mine < base - RETURN_TOLERANCE:
                    reasons.append(f"return_below_20_slot_{name}_{label}")
            whole = block.get("whole") or {}
            base, mine = orders(whole, base_key).get("spread"), orders(whole, key).get("spread")
            if base is None or mine is None or mine > SPREAD_SHARE * base:
                reasons.append(f"spread_not_halved_{name}")
        if reasons:
            failed[key] = reasons
        else:
            eligible.append(int(key))
    eligible.sort()
    return {
        "eligible": [str(n) for n in eligible],
        "pick": str(eligible[0]) if eligible else None,
        "failed": failed,
    }

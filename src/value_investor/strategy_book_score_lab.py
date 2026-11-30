"""Score lab: can a signal score rank strategy-book trades, and how finely (exploratory).

The registered book treats every buy signal as interchangeable: it fills slots in
ticker order. Ranking only pays if a score separates better trades from worse ones.
The rehearsal's selection board showed the screen's value scores do not order
trades inside the buy tier, while price position at the signal does, partly. This
lab scores a few signal scores fixed here before the first run:

- ``price_position``: a fixed score, the mean point-in-time percentile of the
  distance above the 52-week low and the distance from the 200-day average;
- ``fitted_top5`` / ``fitted_top10``: signed means of the features most rank-correlated
  with the trade outcome, chosen on the fit window (development first half,
  2000-2006) only and then frozen;
- ``composite_score``: the screen's own score, as a contrast.

Each is checked on the development second half (2006-2012), which the fit did not
see, and reported on the confirmation window. Decile tables show whether a finer
score carries more information than fifths. Both US windows were already read, and
the ranking rules were chosen after the confirmation board, so this is design input
for the strategy book version review, not evidence. It seals nothing.
"""

from __future__ import annotations

import bisect
import math
import random
import statistics
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from value_investor import strategy_book_observe as sbo
from value_investor import strategy_book_ranking_lab as ranking
from value_investor.strategy_book_rules import SLOT_BOOK_RANDOM_SEED, SLOT_RANDOM_ORDERS

LAB_ID = "strategy-book-score-lab-v0"
LAB_STORE_NAME = "strategy_book_score_lab.json"

FEATURES: tuple[str, ...] = tuple(
    f for f in (*sbo.NUMERIC_SNAPSHOT_FEATURES, *sbo.CHANNEL_NUMERIC_FEATURES) if f != "signal_rank"
)
PRICE_POSITION: tuple[str, ...] = ("lo252_dist_pct", "sma200_dist_pct")
WARMUP_SIGNALS = 250
FIT_MIN_PRESENT = 500
FITTED_MIN_PARTS = 3
DECILES = 10
SKIP_BELOW = 0.2
SCORES: tuple[str, ...] = ("price_position", "fitted_top5", "fitted_top10", "composite_score")
OUTCOME = "decision_return_floor"


def _finite(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _session(episode: Mapping[str, Any]) -> str:
    return str(episode.get("signal_session") or "")[:10]


def percentiles(
    episodes: Sequence[Mapping[str, Any]],
) -> dict[tuple[str, str, str], dict[str, float]]:
    """Each episode's percentile per feature among strictly earlier signal sessions.

    As in the ranking lab: missing until ``WARMUP_SIGNALS`` earlier values exist.
    """
    by_session: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for episode in episodes:
        by_session[_session(episode)].append(episode)
    seen: dict[str, list[float]] = {f: [] for f in FEATURES}
    out: dict[tuple[str, str, str], dict[str, float]] = {}
    for session in sorted(by_session):
        day = by_session[session]
        for episode in day:
            row: dict[str, float] = {}
            for feature in FEATURES:
                value = sbo._feature_number(dict(episode), feature)
                prior = seen[feature]
                if value is None or len(prior) < WARMUP_SIGNALS:
                    continue
                below = bisect.bisect_left(prior, value)
                equal = bisect.bisect_right(prior, value) - below
                row[feature] = (below + 0.5 * equal) / len(prior)
            out[ranking._key(episode)] = row
        for episode in day:
            for feature in FEATURES:
                value = sbo._feature_number(dict(episode), feature)
                if value is not None:
                    bisect.insort(seen[feature], value)
    return out


def _ranks(values: Sequence[float]) -> list[float]:
    order = sorted(range(len(values)), key=lambda i: values[i])
    ranks = [0.0] * len(values)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and values[order[j + 1]] == values[order[i]]:
            j += 1
        for k in range(i, j + 1):
            ranks[order[k]] = (i + j) / 2.0
        i = j + 1
    return ranks


def spearman(xs: Sequence[float], ys: Sequence[float]) -> float | None:
    if len(xs) < 3:
        return None
    rx, ry = _ranks(xs), _ranks(ys)
    mx, my = statistics.fmean(rx), statistics.fmean(ry)
    sxy = sum((a - mx) * (b - my) for a, b in zip(rx, ry, strict=True))
    sxx = sum((a - mx) ** 2 for a in rx)
    syy = sum((b - my) ** 2 for b in ry)
    if not sxx or not syy:
        return None
    return sxy / math.sqrt(sxx * syy)


def fit_weights(
    episodes: Sequence[Mapping[str, Any]],
    pct: Mapping[tuple[str, str, str], Mapping[str, float]],
    top: int,
) -> list[dict[str, Any]]:
    """The ``top`` features by absolute rank correlation with the outcome, with signs."""
    rows = []
    for feature in FEATURES:
        xs, ys = [], []
        for episode in episodes:
            p = (pct.get(ranking._key(episode)) or {}).get(feature)
            y = _finite(episode.get(OUTCOME))
            if p is not None and y is not None:
                xs.append(p)
                ys.append(y)
        if len(xs) < FIT_MIN_PRESENT:
            continue
        rho = spearman(xs, ys)
        if rho is not None:
            rows.append(
                {"feature": feature, "rho": rho, "sign": 1 if rho > 0 else -1, "n": len(xs)}
            )
    rows.sort(key=lambda r: (-abs(r["rho"]), r["feature"]))
    return rows[:top]


def score_of(
    name: str,
    row: Mapping[str, float],
    weights: Mapping[str, Sequence[Mapping[str, Any]]],
) -> float | None:
    if name == "price_position":
        parts = [row[f] for f in PRICE_POSITION if f in row]
        return statistics.fmean(parts) if len(parts) == len(PRICE_POSITION) else None
    if name == "composite_score":
        return row.get("composite_score")
    parts = [
        row[w["feature"]] if w["sign"] > 0 else 1.0 - row[w["feature"]]
        for w in weights.get(name, [])
        if w["feature"] in row
    ]
    return statistics.fmean(parts) if len(parts) >= FITTED_MIN_PARTS else None


# --- Boards ----------------------------------------------------------------------------------


def _buckets(scored: list[tuple[float, Mapping[str, Any]]], count: int) -> list[dict[str, Any]]:
    scored = sorted(scored, key=lambda item: item[0])
    groups: list[list[Mapping[str, Any]]] = [[] for _ in range(count)]
    for index, (_score, episode) in enumerate(scored):
        groups[min(count - 1, index * count // len(scored))].append(episode)
    out = []
    for slot, group in enumerate(groups, start=1):
        stats = ranking._set_stats(group)
        out.append({"bucket": slot, **stats})
    return out


def _order(
    scores: Mapping[tuple[str, str, str], float | None],
) -> Callable[[Mapping[str, Any]], Any]:
    def key(episode: Mapping[str, Any]) -> tuple[str, float, str]:
        value = scores.get(ranking._key(episode))
        return (
            str(episode["fill_session"]),
            -(0.5 if value is None else value),
            str(episode["ticker"]),
        )

    return key


def _random_median(episodes: Sequence[Mapping[str, Any]], seed: int) -> float | None:
    values = []
    for offset in range(SLOT_RANDOM_ORDERS):
        rng = random.Random(seed + offset)
        draws = {id(e): rng.random() for e in sorted(episodes, key=ranking.registered_order)}
        result = ranking.simulate(
            episodes, lambda e, _d=draws: (str(e["fill_session"]), _d[id(e)])
        )["annualised_return"]
        if result is not None:
            values.append(float(result))
    return ranking._median(values)


def score_board(
    episodes: Sequence[Mapping[str, Any]],
    scores: Mapping[tuple[str, str, str], float | None],
    random_median: float | None,
) -> dict[str, Any]:
    scored = [(v, e) for e in episodes if (v := scores.get(ranking._key(e))) is not None]
    xs = [v for v, _e in scored if _finite(_e.get(OUTCOME)) is not None]
    ys = [float(e[OUTCOME]) for _v, e in scored if _finite(e.get(OUTCOME)) is not None]
    rho = spearman(xs, ys)
    n = len(xs)
    fifths = _buckets(scored, 5) if len(scored) >= 5 else []
    deciles = _buckets(scored, DECILES) if len(scored) >= DECILES else []
    ranked = ranking.simulate(episodes, _order(scores))
    keep = [
        e
        for e in episodes
        if (scores.get(ranking._key(e)) is None) or scores[ranking._key(e)] >= SKIP_BELOW
    ]
    skipped = ranking.simulate(keep, _order(scores))

    def gain(result: Mapping[str, Any]) -> float | None:
        mine = result.get("annualised_return")
        return None if mine is None or random_median is None else mine - random_median

    def spread(buckets: list[dict[str, Any]]) -> float | None:
        if not buckets:
            return None
        top, bottom = buckets[-1].get("fair_cost_median"), buckets[0].get("fair_cost_median")
        return None if top is None or bottom is None else top - bottom

    def rises(buckets: list[dict[str, Any]]) -> int | None:
        values = [b.get("fair_cost_median") for b in buckets]
        if not values or any(v is None for v in values):
            return None
        return sum(1 for a, b in zip(values, values[1:], strict=False) if b > a)

    return {
        "scored": len(scored),
        "scored_share": None if not episodes else len(scored) / len(episodes),
        "rank_correlation": rho,
        "rank_correlation_naive_t": None
        if rho is None or n < 3 or abs(rho) >= 1
        else rho * math.sqrt((n - 2) / (1 - rho * rho)),
        "fifths": fifths,
        "deciles": deciles,
        "top_minus_bottom_fifth": spread(fifths),
        "top_minus_bottom_decile": spread(deciles),
        "decile_rises": rises(deciles),
        "slot_book_ranked": ranked.get("annualised_return"),
        "slot_book_ranked_vs_random": gain(ranked),
        "slot_book_skip_bottom_fifth_ranked": skipped.get("annualised_return"),
        "slot_book_skip_bottom_fifth_vs_random": gain(skipped),
    }


def section_board(
    episodes: Sequence[Mapping[str, Any]],
    all_scores: Mapping[str, Mapping[tuple[str, str, str], float | None]],
    seed: int = SLOT_BOOK_RANDOM_SEED,
) -> dict[str, Any]:
    base = ranking.simulate(episodes, ranking.registered_order)
    random_median = _random_median(episodes, seed)
    return {
        "all_signals": ranking._set_stats(episodes),
        "registered_order": {
            "annualised_return": base.get("annualised_return"),
            "random_order_median": random_median,
        },
        "scores": {name: score_board(episodes, s, random_median) for name, s in all_scores.items()},
    }


def lab_boards(
    episodes: Sequence[Mapping[str, Any]],
    windows: Mapping[str, tuple[str, str]],
) -> dict[str, Any]:
    """Fit on the development first half; boards for the fit, check and confirmation windows."""
    ordered = sorted(episodes, key=_session)
    pct = percentiles(ordered)
    dev_first, dev_last = windows["development"]
    (fit_a, fit_b), (check_a, check_b) = ranking.halves_of(dev_first, dev_last)

    def within(first: str, last: str) -> list[Mapping[str, Any]]:
        return [e for e in ordered if first <= _session(e) <= last]

    fit_rows = within(fit_a, fit_b)
    weights = {
        "fitted_top5": fit_weights(fit_rows, pct, 5),
        "fitted_top10": fit_weights(fit_rows, pct, 10),
    }
    all_scores = {
        name: {
            ranking._key(e): score_of(name, pct.get(ranking._key(e)) or {}, weights)
            for e in ordered
        }
        for name in SCORES
    }
    sections: dict[str, tuple[str, str]] = {
        "fit": (fit_a, fit_b),
        "check": (check_a, check_b),
    }
    for name, (first, last) in windows.items():
        sections[f"{name}_whole"] = (first, last)
        if name != "development":
            for label, (a, b) in zip(
                ("first_half", "second_half"), ranking.halves_of(first, last), strict=True
            ):
                sections[f"{name}_{label}"] = (a, b)
    boards = {
        key: {"signal_window": {"first": a, "last": b}, **section_board(within(a, b), all_scores)}
        for key, (a, b) in sections.items()
    }
    return {"weights": weights, "boards": boards}


def apply_choice_rule(boards: Mapping[str, Any]) -> dict[str, Any]:
    """Fixed before the lab first ran (owner, 2026-11-30).

    A score is eligible when, on the check window (development second half, unseen
    by the fit), its rank correlation with the outcome is above zero, its top fifth's
    median beats its bottom fifth's, and the 20-slot book ranked by it beats the
    random-order median; and in both confirmation halves the ranked book also beats
    the random-order median. The pick is the eligible score with the largest
    check-window gain. No eligible score means no pick.
    """
    failed: dict[str, list[str]] = {}
    eligible: list[tuple[float, str]] = []
    check = (boards.get("check") or {}).get("scores") or {}
    for name in SCORES:
        row = check.get(name) or {}
        reasons = []
        if (row.get("rank_correlation") or 0.0) <= 0:
            reasons.append("rank_correlation_not_positive_check")
        if (row.get("top_minus_bottom_fifth") or 0.0) <= 0:
            reasons.append("top_fifth_not_above_bottom_check")
        gain = row.get("slot_book_ranked_vs_random")
        if gain is None or gain <= 0:
            reasons.append("ranked_book_not_above_random_check")
        for label in ("confirmation_first_half", "confirmation_second_half"):
            half = ((boards.get(label) or {}).get("scores") or {}).get(name) or {}
            value = half.get("slot_book_ranked_vs_random")
            if value is None or value <= 0:
                reasons.append(f"ranked_book_not_above_random_{label}")
        if reasons:
            failed[name] = reasons
        else:
            eligible.append((float(gain), name))
    eligible.sort(key=lambda item: (-item[0], item[1]))
    return {
        "eligible": [name for _gain, name in eligible],
        "pick": eligible[0][1] if eligible else None,
        "failed": failed,
    }

"""Score lab: a screen that reliably finds quick market-beating trades (exploratory).

Owner direction (2026-11-30): use the licensed US data while we have it. The target
is not the best historical trades but a screen that reliably finds trades with good
market outperformance, ideally turning over quickly so the capital compounds. So the
primary outcome is **outperformance per capital-year**: each episode's
``matched_excess`` divided by the years it held capital (calendar days from
``fill_session`` to ``exit_session`` over ``DAYS_PER_YEAR``, with days floored at
``MIN_DAYS_HELD`` so a very short trade cannot blow up the ratio). Outperformance per
trade (``matched_excess``) and the fair-cost return (``decision_return_floor``) are
reported beside it.

The registered book treats every buy signal as interchangeable and fills slots in
ticker order. This lab scores a few signal scores fixed here before the first run:

- ``price_position``: a fixed score, the mean point-in-time percentile of the
  distance above the 52-week low and the distance from the 200-day average;
- ``fitted_top5`` / ``fitted_top10``: signed means of the features most rank-correlated
  with outperformance per capital-year, chosen on the fit window (development first
  half, 2000-2006) only and then frozen;
- ``screen_composite``: the screen's own ``composite_score``, as a contrast.

Each is checked on the development second half (2006-2012), which the fit did not
see, and reported on the confirmation window and its halves. Per score:

- rank correlation with each outcome;
- fifths and deciles by score, each with count, hit rate (share beating the market),
  median and mean outperformance, median days held, capital-days excess (sum of
  outperformance over sum of years held) and median fair-cost return;
- the 20-slot book ranked by the score, and with the bottom fifth skipped, against the
  random-order median;
- a **screen**: keep only signals whose score is in the top half / top fifth. The cut
  is on the score's point-in-time percentile among strictly earlier signals (the
  fitted scores are means of percentiles, so their raw values bunch near 0.5 and a
  fixed raw cut would keep far fewer than a fifth). Before ``WARMUP_SIGNALS`` earlier
  scored signals exist, or when a signal has no score, it is not kept. The kept set
  is compared with every signal of the window.

The choice rule is ``apply_choice_rule``. Both US windows were already read and the
ranking rules were chosen after the confirmation board, so this is design input for
the strategy book version review, not evidence. It seals nothing.
"""

from __future__ import annotations

import bisect
import math
import random
import statistics
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from datetime import date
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
SCORES: tuple[str, ...] = ("price_position", "fitted_top5", "fitted_top10", "screen_composite")

OUTCOME = "excess_per_year"
SECONDARY_OUTCOMES: tuple[str, ...] = ("matched_excess", "decision_return_floor")
DAYS_PER_YEAR = 365.0
MIN_DAYS_HELD = 5
SCREEN_CUTS: dict[str, float] = {"top_half": 0.5, "top_fifth": 0.8}
CHOICE_SCREEN = "top_fifth"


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


def days_held(episode: Mapping[str, Any]) -> int | None:
    """Calendar days from fill to exit, floored at ``MIN_DAYS_HELD``."""
    try:
        fill = date.fromisoformat(str(episode.get("fill_session") or "")[:10])
        exit_ = date.fromisoformat(str(episode.get("exit_session") or "")[:10])
    except ValueError:
        return None
    return max((exit_ - fill).days, MIN_DAYS_HELD)


def with_outcomes(episode: Mapping[str, Any]) -> dict[str, Any]:
    """A shallow copy carrying ``days_held``, ``years_held`` and ``excess_per_year``."""
    days = days_held(episode)
    excess = _finite(episode.get("matched_excess"))
    years = None if days is None else days / DAYS_PER_YEAR
    return {
        **episode,
        "days_held": days,
        "years_held": years,
        OUTCOME: None if years is None or excess is None else excess / years,
    }


def _pit_percentiles(
    episodes: Sequence[Mapping[str, Any]],
    columns: Sequence[str],
    value: Callable[[Mapping[str, Any], str], float | None],
) -> dict[tuple[str, str, str], dict[str, float]]:
    by_session: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for episode in episodes:
        by_session[_session(episode)].append(episode)
    seen: dict[str, list[float]] = {c: [] for c in columns}
    out: dict[tuple[str, str, str], dict[str, float]] = {}
    for session in sorted(by_session):
        day = by_session[session]
        values = [{c: value(e, c) for c in columns} for e in day]
        for episode, row_values in zip(day, values, strict=True):
            row: dict[str, float] = {}
            for column, number in row_values.items():
                prior = seen[column]
                if number is None or len(prior) < WARMUP_SIGNALS:
                    continue
                below = bisect.bisect_left(prior, number)
                equal = bisect.bisect_right(prior, number) - below
                row[column] = (below + 0.5 * equal) / len(prior)
            out[ranking._key(episode)] = row
        for row_values in values:
            for column, number in row_values.items():
                if number is not None:
                    bisect.insort(seen[column], number)
    return out


def percentiles(
    episodes: Sequence[Mapping[str, Any]],
) -> dict[tuple[str, str, str], dict[str, float]]:
    """Each episode's percentile per feature among strictly earlier signal sessions.

    As in the ranking lab: missing until ``WARMUP_SIGNALS`` earlier values exist.
    """
    return _pit_percentiles(episodes, FEATURES, ranking.feature_value)


def score_percentiles(
    episodes: Sequence[Mapping[str, Any]],
    all_scores: Mapping[str, Mapping[tuple[str, str, str], float | None]],
) -> dict[tuple[str, str, str], dict[str, float]]:
    """Each episode's score percentile among strictly earlier signals' scores (the screen)."""
    return _pit_percentiles(
        episodes, tuple(all_scores), lambda e, name: all_scores[name].get(ranking._key(e))
    )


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
    """The ``top`` features by absolute rank correlation with ``OUTCOME``, with signs."""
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
    if name == "screen_composite":
        return row.get("composite_score")
    parts = [
        row[w["feature"]] if w["sign"] > 0 else 1.0 - row[w["feature"]]
        for w in weights.get(name, [])
        if w["feature"] in row
    ]
    return statistics.fmean(parts) if len(parts) >= FITTED_MIN_PARTS else None


# --- Boards ----------------------------------------------------------------------------------


def trade_stats(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Reliability and turnover of a set of trades (episodes carrying ``with_outcomes``)."""
    excess = [v for r in rows if (v := _finite(r.get("matched_excess"))) is not None]
    fair = [v for r in rows if (v := _finite(r.get("decision_return_floor"))) is not None]
    days = [float(r["days_held"]) for r in rows if r.get("days_held") is not None]
    per_year = [v for r in rows if (v := _finite(r.get(OUTCOME))) is not None]
    paired = [
        (float(r["matched_excess"]), float(r["years_held"]))
        for r in rows
        if _finite(r.get("matched_excess")) is not None and r.get("years_held")
    ]
    capital_years = sum(y for _e, y in paired)
    return {
        "count": len(rows),
        "hit_rate": None if not excess else sum(v > 0 for v in excess) / len(excess),
        "matched_excess_median": ranking._median(excess),
        "matched_excess_mean": ranking._mean(excess),
        "excess_per_year_median": ranking._median(per_year),
        "capital_days_excess": None
        if not capital_years
        else sum(e for e, _y in paired) / capital_years,
        "days_held_median": ranking._median(days),
        "fair_cost_median": ranking._median(fair),
    }


def _buckets(scored: list[tuple[float, Mapping[str, Any]]], count: int) -> list[dict[str, Any]]:
    scored = sorted(scored, key=lambda item: item[0])
    groups: list[list[Mapping[str, Any]]] = [[] for _ in range(count)]
    for index, (_score, episode) in enumerate(scored):
        groups[min(count - 1, index * count // len(scored))].append(episode)
    return [{"bucket": slot, **trade_stats(group)} for slot, group in enumerate(groups, start=1)]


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


def _minus(a: float | None, b: float | None) -> float | None:
    return None if a is None or b is None else a - b


def _correlation(scored: list[tuple[float, Mapping[str, Any]]], outcome: str) -> dict[str, Any]:
    pairs = [(v, y) for v, e in scored if (y := _finite(e.get(outcome))) is not None]
    rho = spearman([v for v, _y in pairs], [y for _v, y in pairs])
    n = len(pairs)
    return {
        "rho": rho,
        "naive_t": None
        if rho is None or n < 3 or abs(rho) >= 1
        else rho * math.sqrt((n - 2) / (1 - rho * rho)),
    }


def screen_board(
    episodes: Sequence[Mapping[str, Any]],
    score_pct: Mapping[tuple[str, str, str], Mapping[str, float]],
    name: str,
    cut: float,
    base: Mapping[str, Any],
) -> dict[str, Any]:
    """Signals whose point-in-time score percentile is at least ``cut``, against all signals."""
    kept = [
        e
        for e in episodes
        if (p := (score_pct.get(ranking._key(e)) or {}).get(name)) is not None and p >= cut
    ]
    stats = trade_stats(kept)
    book = ranking.simulate(kept, ranking.registered_order).get("annualised_return")
    every = base["all_signals"]
    return {
        "count": len(kept),
        "cut": cut,
        "kept": stats,
        "kept_share": None if not episodes else len(kept) / len(episodes),
        "hit_rate_gain": _minus(stats["hit_rate"], every.get("hit_rate")),
        "capital_days_excess_gain": _minus(
            stats["capital_days_excess"], every.get("capital_days_excess")
        ),
        "slot_book": book,
        "slot_book_vs_registered": _minus(book, base["registered_order"]["annualised_return"]),
        "slot_book_vs_random": _minus(book, base["registered_order"]["random_order_median"]),
    }


def score_board(
    episodes: Sequence[Mapping[str, Any]],
    name: str,
    scores: Mapping[tuple[str, str, str], float | None],
    score_pct: Mapping[tuple[str, str, str], Mapping[str, float]],
    base: Mapping[str, Any],
) -> dict[str, Any]:
    random_median = base["registered_order"]["random_order_median"]
    scored = [(v, e) for e in episodes if (v := scores.get(ranking._key(e))) is not None]
    fifths = _buckets(scored, 5) if len(scored) >= 5 else []
    deciles = _buckets(scored, DECILES) if len(scored) >= DECILES else []
    ranked = ranking.simulate(episodes, _order(scores))
    keep = [
        e
        for e in episodes
        if (p := (score_pct.get(ranking._key(e)) or {}).get(name)) is None or p >= SKIP_BELOW
    ]
    skipped = ranking.simulate(keep, _order(scores))

    def spread(buckets: list[dict[str, Any]]) -> float | None:
        if not buckets:
            return None
        return _minus(buckets[-1].get("capital_days_excess"), buckets[0].get("capital_days_excess"))

    def rises(buckets: list[dict[str, Any]]) -> int | None:
        values = [b.get("capital_days_excess") for b in buckets]
        if not values or any(v is None for v in values):
            return None
        return sum(1 for a, b in zip(values, values[1:], strict=False) if b > a)

    correlations = {o: _correlation(scored, o) for o in (OUTCOME, *SECONDARY_OUTCOMES)}
    return {
        "scored": len(scored),
        "scored_share": None if not episodes else len(scored) / len(episodes),
        "rank_correlation": correlations[OUTCOME]["rho"],
        "rank_correlation_naive_t": correlations[OUTCOME]["naive_t"],
        "rank_correlation_matched_excess": correlations["matched_excess"]["rho"],
        "rank_correlation_fair_cost": correlations["decision_return_floor"]["rho"],
        "fifths": fifths,
        "deciles": deciles,
        "top_minus_bottom_fifth": spread(fifths),
        "top_minus_bottom_decile": spread(deciles),
        "decile_rises": rises(deciles),
        "slot_book_ranked": ranked.get("annualised_return"),
        "slot_book_ranked_vs_random": _minus(ranked.get("annualised_return"), random_median),
        "slot_book_skip_bottom_fifth_ranked": skipped.get("annualised_return"),
        "slot_book_skip_bottom_fifth_vs_random": _minus(
            skipped.get("annualised_return"), random_median
        ),
        "screens": {
            label: screen_board(episodes, score_pct, name, cut, base)
            for label, cut in SCREEN_CUTS.items()
        },
    }


def section_board(
    episodes: Sequence[Mapping[str, Any]],
    all_scores: Mapping[str, Mapping[tuple[str, str, str], float | None]],
    score_pct: Mapping[tuple[str, str, str], Mapping[str, float]],
    seed: int = SLOT_BOOK_RANDOM_SEED,
) -> dict[str, Any]:
    registered = ranking.simulate(episodes, ranking.registered_order)
    base = {
        "all_signals": trade_stats(episodes),
        "registered_order": {
            "annualised_return": registered.get("annualised_return"),
            "random_order_median": _random_median(episodes, seed),
        },
    }
    return {
        **base,
        "scores": {
            name: score_board(episodes, name, s, score_pct, base) for name, s in all_scores.items()
        },
    }


def lab_boards(
    episodes: Sequence[Mapping[str, Any]],
    windows: Mapping[str, tuple[str, str]],
) -> dict[str, Any]:
    """Fit on the development first half; boards for the fit, check and confirmation windows."""
    ordered = [with_outcomes(e) for e in sorted(episodes, key=_session)]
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
    score_pct = score_percentiles(ordered, all_scores)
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
        key: {
            "signal_window": {"first": a, "last": b},
            **section_board(within(a, b), all_scores, score_pct),
        }
        for key, (a, b) in sections.items()
    }
    return {"weights": weights, "boards": boards}


def apply_choice_rule(boards: Mapping[str, Any]) -> dict[str, Any]:
    """Fixed before the lab first ran (owner, 2026-11-30).

    A score is eligible when, on the check window (development second half, unseen by
    the fit), its rank correlation with outperformance per capital-year is above zero
    and its top-fifth screen has both a higher capital-days excess and a higher hit
    rate than all signals; and in both confirmation halves its top-fifth screen's
    capital-days excess is above all signals'. The pick is the eligible score with the
    largest check-window capital-days excess gain of its top-fifth screen. No eligible
    score means no pick. A cell suppressed for size counts as a failure.
    """
    failed: dict[str, list[str]] = {}
    eligible: list[tuple[float, str]] = []

    def screen(section: str, name: str) -> Mapping[str, Any]:
        row = ((boards.get(section) or {}).get("scores") or {}).get(name) or {}
        return (row.get("screens") or {}).get(CHOICE_SCREEN) or {}

    for name in SCORES:
        row = ((boards.get("check") or {}).get("scores") or {}).get(name) or {}
        reasons = []
        rho = row.get("rank_correlation")
        if rho is None or rho <= 0:
            reasons.append("rank_correlation_not_positive_check")
        check = screen("check", name)
        gain = check.get("capital_days_excess_gain")
        if gain is None or gain <= 0:
            reasons.append("screen_capital_days_excess_not_above_all_check")
        hit = check.get("hit_rate_gain")
        if hit is None or hit <= 0:
            reasons.append("screen_hit_rate_not_above_all_check")
        for label in ("confirmation_first_half", "confirmation_second_half"):
            value = screen(label, name).get("capital_days_excess_gain")
            if value is None or value <= 0:
                reasons.append(f"screen_capital_days_excess_not_above_all_{label}")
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

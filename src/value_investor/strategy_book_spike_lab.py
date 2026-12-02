"""Spike lab: sell a held name on a short-term price spike and buy it back (exploratory).

Owner question (2026-12-02): if a fast rise in a held name tends, on average, to
fall back towards its trend within days, can the book sell into the spike and buy
back lower? Strategy part served: the exit and hold rules.

The lab replays the primary's own mature, closed episodes on their daily closes.
The registered episode is unchanged: the same fill, the same exit session and the
same exit price. A variant only adds sell-and-buy-back round trips inside it.

* **Trigger** (at a close ``t`` while held): the rise over ``k`` sessions,
  ``close[t] / close[t-k] - 1``, divided by the name's trailing volatility scaled to
  ``k`` sessions (standard deviation of the 60 daily returns ending at ``t-k``, so
  the spike does not inflate its own yardstick) is at least ``z``; or, for the plain
  variant, the rise is at least ``pct``. Only closes up to ``t`` are read.
* **Sale** at the next session's close, as the walk fills its exits.
* **Buy-back** at the close after the first close at or below the reference (the
  close ``k`` sessions before the trigger, or the 20-session average at the
  trigger), or at the close ``wait`` sessions after the sale, whichever is first.
* **Cap**: the registered exit session ends the episode. If it comes while the
  name is sold, the variant stays out; nothing is bought back.

Costs: each completed round trip pays the episode's fair sell and buy costs and an
extra round-trip cost; the stress basis also pays 0.5% stamp duty on each
buy-back, as a UK book would. The episode's own buy at the fill and sell at the
end are the registered ones.

Both rehearsal windows were already read, so a pick is design input for the
strategy book version review, not evidence. It seals nothing.
"""

from __future__ import annotations

import math
import statistics
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Any

import numpy as np

from value_investor.strategy_book_observe import entry_week
from value_investor.strategy_book_ranking_lab import halves_of

LAB_ID = "strategy-book-spike-lab-v0"
LAB_STORE_NAME = "strategy_book_spike_lab.json"
LAB_PREFIX = "spike_"

VOL_WINDOW = 60
SMA_WINDOW = 20
WAIT_SESSIONS = 10
EXTRA_ROUND_TRIP_COST = 0.001
STRESS_STAMP_ON_REBUY = 0.005
REFERENCE_PRE_SPIKE = "pre_spike_close"
REFERENCE_SMA = "sma20"
REFERENCES = (REFERENCE_PRE_SPIKE, REFERENCE_SMA)
COST_BASES: dict[str, float] = {
    "rehearsal_cost": 0.0,
    "stress_cost": STRESS_STAMP_ON_REBUY,
}
CHOICE_BASIS = "stress_cost"
REVERTED_SHARE_ABOVE = 0.5

HOW_REVERSION = "reversion"
HOW_WAIT = "wait"
HOW_STAYED_OUT = "stayed_out"


@dataclass(frozen=True)
class SpikeRule:
    """One variant. Exactly one of ``z`` (volatility units) and ``pct`` is set."""

    name: str
    k: int
    z: float | None = None
    pct: float | None = None
    reference: str = REFERENCE_PRE_SPIKE
    wait: int = WAIT_SESSIONS

    def __post_init__(self) -> None:
        if self.k < 1 or self.wait < 1:
            raise ValueError("k and wait must be at least 1")
        if (self.z is None) == (self.pct is None):
            raise ValueError("set exactly one of z and pct")
        if self.reference not in REFERENCES:
            raise ValueError(f"unknown reference: {self.reference}")

    @property
    def column(self) -> str:
        return LAB_PREFIX + self.name

    def describe(self) -> dict[str, Any]:
        return {
            "column": self.column,
            "rise_sessions": self.k,
            "volatility_units": self.z,
            "rise_share": self.pct,
            "buy_back_reference": self.reference,
            "buy_back_wait_sessions": self.wait,
        }


# Fixed before the lab is first run (owner design, 2026-12-02). Eight variants keep
# the multiple-testing burden modest.
SPIKE_RULES: tuple[SpikeRule, ...] = (
    SpikeRule("k1_z2", 1, z=2.0),
    SpikeRule("k1_z3", 1, z=3.0),
    SpikeRule("k3_z2", 3, z=2.0),
    SpikeRule("k3_z3", 3, z=3.0),
    SpikeRule("k5_z2", 5, z=2.0),
    SpikeRule("k5_z3", 5, z=3.0),
    SpikeRule("k5_pct10", 5, pct=0.10),
    SpikeRule("k3_z3_sma20", 3, z=3.0, reference=REFERENCE_SMA),
)


# --- Price series ----------------------------------------------------------------------------


class SpikeSeries:
    """Causal spike readings on one name's adjusted closes, cached per rise length."""

    def __init__(self, closes: Sequence[float]):
        self.closes = np.asarray(closes, dtype=float)
        self._rise: dict[int, np.ndarray] = {}
        self._z: dict[int, np.ndarray] = {}
        self._sma: np.ndarray | None = None
        self._masks: dict[tuple[int, float | None, float | None], np.ndarray] = {}

    def __len__(self) -> int:
        return len(self.closes)

    def rise(self, k: int) -> np.ndarray:
        """``close[t] / close[t-k] - 1``; NaN where ``t < k`` or a close is not positive."""
        if k not in self._rise:
            c = self.closes
            out = np.full(len(c), np.nan)
            if len(c) > k:
                with np.errstate(divide="ignore", invalid="ignore"):
                    out[k:] = c[k:] / c[:-k] - 1.0
                bad = ~(c > 0)
                out[bad] = np.nan
                out[k:][bad[:-k]] = np.nan
            self._rise[k] = out
        return self._rise[k]

    def zscore(self, k: int) -> np.ndarray:
        """Rise over ``k`` sessions in units of trailing volatility scaled to ``k`` sessions.

        The volatility at ``t`` is the sample standard deviation of the ``VOL_WINDOW``
        daily returns ending at ``t-k``: known at the close of ``t`` and outside the rise.
        """
        if k not in self._z:
            c = self.closes
            n = len(c)
            out = np.full(n, np.nan)
            daily = np.full(n, np.nan)
            if n > 1:
                with np.errstate(divide="ignore", invalid="ignore"):
                    daily[1:] = c[1:] / c[:-1] - 1.0
                daily[1:][~((c[1:] > 0) & (c[:-1] > 0))] = np.nan
            # sigma_end[j]: std of daily[j - VOL_WINDOW + 1 .. j]; NaN if any is NaN.
            sigma_end = np.full(n, np.nan)
            if n > VOL_WINDOW:
                finite = np.isfinite(daily)
                filled = np.where(finite, daily, 0.0)
                s1 = np.concatenate(([0.0], np.cumsum(filled)))
                s2 = np.concatenate(([0.0], np.cumsum(filled * filled)))
                bad = np.concatenate(([0], np.cumsum(~finite)))
                ends = np.arange(VOL_WINDOW, n)
                starts = ends - VOL_WINDOW + 1
                total = s1[ends + 1] - s1[starts]
                squares = s2[ends + 1] - s2[starts]
                var = (squares - total * total / VOL_WINDOW) / (VOL_WINDOW - 1)
                ok = (bad[ends + 1] - bad[starts]) == 0
                sigma_end[ends] = np.where(ok, np.sqrt(np.maximum(var, 0.0)), np.nan)
            if n > k:
                sigma = np.full(n, np.nan)
                sigma[k:] = sigma_end[:-k]
                with np.errstate(divide="ignore", invalid="ignore"):
                    out = self.rise(k) / (sigma * math.sqrt(k))
                out[~(sigma > 0)] = np.nan
            self._z[k] = out
        return self._z[k]

    def sma(self) -> np.ndarray:
        """Average of the ``SMA_WINDOW`` closes ending at ``t``; NaN before that."""
        if self._sma is None:
            c = self.closes
            out = np.full(len(c), np.nan)
            if len(c) >= SMA_WINDOW:
                sums = np.concatenate(([0.0], np.cumsum(c)))
                out[SMA_WINDOW - 1 :] = (sums[SMA_WINDOW:] - sums[:-SMA_WINDOW]) / SMA_WINDOW
            self._sma = out
        return self._sma

    def trigger_mask(self, rule: SpikeRule) -> np.ndarray:
        key = (rule.k, rule.z, rule.pct)
        if key not in self._masks:
            with np.errstate(invalid="ignore"):
                if rule.z is not None:
                    mask = (self.zscore(rule.k) >= rule.z) & (self.rise(rule.k) > 0)
                else:
                    mask = self.rise(rule.k) >= float(rule.pct or 0.0)
            self._masks[key] = mask
        return self._masks[key]

    def reference(self, rule: SpikeRule, t: int) -> float:
        if rule.reference == REFERENCE_SMA:
            return float(self.sma()[t])
        return float(self.closes[t - rule.k])


# --- Replay ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class RoundTrip:
    """One trigger inside an episode. ``buy_index`` is None when the variant stayed out."""

    trigger_index: int
    sale_index: int
    reference: float
    buy_index: int | None
    how: str


def replay(series: SpikeSeries, rule: SpikeRule, fill: int, exit_index: int) -> list[RoundTrip]:
    """Sell-and-buy-back round trips inside one held episode, in order.

    Held from the close of ``fill`` (and of each buy-back). A trigger is a close
    strictly after the latest buy whose sale (the next close) is strictly before the
    registered exit session. Reads closes up to the session it acts on only.
    """
    if exit_index - fill < 2:
        return []
    mask = series.trigger_mask(rule)
    candidates = np.flatnonzero(mask[fill + 1 : exit_index - 1]) + fill + 1
    closes = series.closes
    trips: list[RoundTrip] = []
    held_from = fill
    pointer = 0
    while pointer < len(candidates):
        t = int(candidates[pointer])
        if t <= held_from:
            pointer += 1
            continue
        sale = t + 1
        reference = series.reference(rule, t)
        wait_buy = sale + rule.wait
        window = closes[sale:wait_buy]
        hits = np.flatnonzero(window <= reference) if math.isfinite(reference) else []
        if len(hits):
            buy, how = sale + int(hits[0]) + 1, HOW_REVERSION
        else:
            buy, how = wait_buy, HOW_WAIT
        if buy >= exit_index:
            trips.append(RoundTrip(t, sale, reference, None, HOW_STAYED_OUT))
            break
        trips.append(RoundTrip(t, sale, reference, buy, how))
        held_from = buy
        pointer = int(np.searchsorted(candidates, buy, side="right"))
    return trips


@dataclass(frozen=True)
class Costs:
    buy: float
    sell: float
    extra_round_trip: float = EXTRA_ROUND_TRIP_COST
    stamp_on_rebuy: float = 0.0

    @property
    def rebuy(self) -> float:
        return self.buy + self.extra_round_trip + self.stamp_on_rebuy


@dataclass
class TripOutcome:
    gain: float
    reverted: bool
    missed_runner: bool
    how: str
    sessions_out: int


@dataclass
class EpisodeOutcome:
    fair_cost: float
    gross: float
    trips: list[TripOutcome] = field(default_factory=list)


def score(
    closes: np.ndarray, trips: Sequence[RoundTrip], fill: int, exit_index: int, costs: Costs
) -> EpisodeOutcome:
    """Fair-cost and gross return of the episode with its round trips.

    Wealth compounds through each completed round trip, paying the sell, the
    re-buy and the extra cost at the time of the trade. The fill's buy and the
    final sell (the registered exit, or the sale the variant stayed out after) are
    subtracted as the registered episode subtracts them, so with no trips the
    result is the registered fair-cost return.
    """
    entry = float(closes[fill])
    exit_px = float(closes[exit_index])
    wealth = gross = 1.0
    start = entry
    outcomes: list[TripOutcome] = []
    ended_out = False
    for trip in trips:
        sale_px = float(closes[trip.sale_index])
        wealth *= sale_px / start
        gross *= sale_px / start
        if trip.buy_index is None:
            outcomes.append(
                TripOutcome(
                    gain=sale_px / exit_px - 1.0,
                    reverted=exit_px < sale_px,
                    missed_runner=exit_px > sale_px,
                    how=trip.how,
                    sessions_out=exit_index - trip.sale_index,
                )
            )
            ended_out = True
            break
        buy_px = float(closes[trip.buy_index])
        wealth *= (1.0 - costs.sell) * (1.0 - costs.rebuy)
        outcomes.append(
            TripOutcome(
                gain=(sale_px / buy_px) * (1.0 - costs.sell) * (1.0 - costs.rebuy) - 1.0,
                reverted=buy_px < sale_px,
                missed_runner=trip.how == HOW_WAIT and buy_px > sale_px,
                how=trip.how,
                sessions_out=trip.buy_index - trip.sale_index,
            )
        )
        start = buy_px
    if not ended_out:
        wealth *= exit_px / start
        gross *= exit_px / start
    return EpisodeOutcome(
        fair_cost=wealth - 1.0 - costs.buy - costs.sell, gross=gross - 1.0, trips=outcomes
    )


def _finite(value: Any) -> float | None:
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


@dataclass
class EpisodeRow:
    """One replayed episode: the registered outcome and each variant's, per cost basis."""

    signal_session: str
    week: str
    held_sessions: int
    held_calendar_days: float
    fair_cost: float
    hold_gross: float
    matched_excess: float | None
    variants: dict[str, dict[str, EpisodeOutcome]]


class SpikeReplay:
    """Replays each batch's primary episodes on that batch's closes; keeps outcomes only."""

    def __init__(
        self,
        rules: Sequence[SpikeRule] = SPIKE_RULES,
        extra_round_trip: float = EXTRA_ROUND_TRIP_COST,
    ):
        self.rules = tuple(rules)
        self.extra_round_trip = extra_round_trip
        self.rows: list[EpisodeRow] = []
        self.skipped: dict[str, int] = defaultdict(int)
        self.registered_mismatch = 0

    def add(self, specs: Iterable[Any], episodes: Iterable[Mapping[str, Any]]) -> None:
        downloads: dict[str, Any] = {}
        for spec in specs:
            for download in spec.downloads or []:
                downloads.setdefault(str(spec.ticker), download)
                break
        series: dict[str, SpikeSeries] = {}
        for episode in episodes:
            self._add_episode(episode, downloads, series)

    def _add_episode(
        self,
        episode: Mapping[str, Any],
        downloads: Mapping[str, Any],
        series: dict[str, SpikeSeries],
    ) -> None:
        if episode.get("status") != "closed" or not episode.get("exit_session"):
            self.skipped["still_open"] += 1
            return
        ticker = str(episode.get("ticker"))
        download = downloads.get(ticker)
        if download is None:
            self.skipped["no_closes"] += 1
            return
        fill = download.find(date.fromisoformat(str(episode["fill_session"])[:10]))
        exit_index = download.find(date.fromisoformat(str(episode["exit_session"])[:10]))
        if fill is None or exit_index is None or exit_index <= fill:
            self.skipped["sessions_not_found"] += 1
            return
        if ticker not in series:
            series[ticker] = SpikeSeries(download.closes)
        tape = series[ticker]
        held = tape.closes[fill : exit_index + 1]
        if not (np.all(np.isfinite(held)) and np.all(held > 0)):
            self.skipped["bad_closes"] += 1
            return
        buy = float(episode.get("buy_cost_pct") or 0.0)
        sell = float(episode.get("sell_cost_pct") or 0.0)
        bases = {
            basis: Costs(buy, sell, self.extra_round_trip, stamp)
            for basis, stamp in COST_BASES.items()
        }
        hold = score(tape.closes, [], fill, exit_index, bases["rehearsal_cost"])
        registered = _finite(episode.get("decision_return_floor"))
        if registered is None:
            self.skipped["no_registered_return"] += 1
            return
        if abs(hold.fair_cost - registered) > 1e-9:
            self.registered_mismatch += 1
        variants: dict[str, dict[str, EpisodeOutcome]] = {}
        for rule in self.rules:
            trips = replay(tape, rule, fill, exit_index)
            variants[rule.column] = {
                basis: score(tape.closes, trips, fill, exit_index, costs)
                for basis, costs in bases.items()
            }
        fill_day = date.fromisoformat(str(episode["fill_session"])[:10])
        days = _finite(episode.get("held_calendar_days"))
        self.rows.append(
            EpisodeRow(
                signal_session=str(episode.get("signal_session"))[:10],
                week=entry_week(fill_day),
                held_sessions=exit_index - fill,
                held_calendar_days=float(
                    days
                    if days is not None
                    else (date.fromisoformat(str(episode["exit_session"])[:10]) - fill_day).days
                ),
                fair_cost=registered,
                hold_gross=hold.gross,
                matched_excess=_finite(episode.get("matched_excess")),
                variants=variants,
            )
        )


# --- Boards ----------------------------------------------------------------------------------


def _median(values: list[float]) -> float | None:
    return float(statistics.median(values)) if values else None


def _mean(values: list[float]) -> float | None:
    return float(statistics.fmean(values)) if values else None


def _week_error(by_week: Mapping[str, list[float]]) -> float | None:
    means = [statistics.fmean(values) for values in by_week.values() if values]
    if len(means) < 2:
        return None
    return statistics.stdev(means) / math.sqrt(len(means))


def _capital_days(fair: Iterable[float], days: Iterable[float]) -> float | None:
    """Fair-cost return per capital-year: summed returns over summed calendar days, × 365."""
    total_days = 0.0
    total = 0.0
    for value, held in zip(fair, days, strict=True):
        total += value
        total_days += held
    return None if total_days <= 0 else total / total_days * 365


def registered_board(rows: Sequence[EpisodeRow]) -> dict[str, Any]:
    fair = [row.fair_cost for row in rows]
    excess = [row.matched_excess for row in rows if row.matched_excess is not None]
    return {
        "count": len(rows),
        "fair_cost_median": _median(fair),
        "fair_cost_mean": _mean(fair),
        "matched_excess_median": _median(excess),
        "matched_excess_mean": _mean(excess),
        "held_sessions_median": _median([float(row.held_sessions) for row in rows]),
        "capital_days_return": _capital_days(fair, [row.held_calendar_days for row in rows]),
    }


def _basis_board(rows: Sequence[EpisodeRow], column: str, basis: str) -> dict[str, Any]:
    fair: list[float] = []
    excess: list[float] = []
    diffs: list[float] = []
    triggered_diffs: list[float] = []
    by_week: dict[str, list[float]] = defaultdict(list)
    gains: list[float] = []
    missed: list[float] = []
    invested_days: list[float] = []
    for row in rows:
        outcome = row.variants[column][basis]
        fair.append(outcome.fair_cost)
        if row.matched_excess is not None:
            # The basket over the same sessions is unchanged; sold days earn nothing.
            excess.append(row.matched_excess + (outcome.gross - row.hold_gross))
        diff = outcome.fair_cost - row.fair_cost
        diffs.append(diff)
        by_week[row.week].append(diff)
        if outcome.trips:
            triggered_diffs.append(diff)
        gains.extend(trip.gain for trip in outcome.trips)
        missed.extend(trip.gain for trip in outcome.trips if trip.missed_runner)
        out = sum(trip.sessions_out for trip in outcome.trips)
        share_in = 1.0 - out / row.held_sessions if row.held_sessions else 1.0
        invested_days.append(row.held_calendar_days * share_in)
    error = _week_error(by_week)
    mean = _mean(diffs)
    return {
        "count": len(rows),
        "fair_cost_median": _median(fair),
        "fair_cost_mean": _mean(fair),
        "matched_excess_median": _median(excess),
        "matched_excess_mean": _mean(excess),
        "paired": {
            "count": len(diffs),
            "entry_weeks": len(by_week),
            "mean_difference": mean,
            "median_difference": _median(diffs),
            "standard_error": error,
            "t": None if mean is None or not error else mean / error,
            "share_variant_better": None if not diffs else sum(d > 0 for d in diffs) / len(diffs),
            "share_variant_worse": None if not diffs else sum(d < 0 for d in diffs) / len(diffs),
        },
        "paired_triggered_only": {
            "count": len(triggered_diffs),
            "mean_difference": _mean(triggered_diffs),
            "median_difference": _median(triggered_diffs),
        },
        "gain_per_trigger": {
            "count": len(gains),
            "median": _median(gains),
            "mean": _mean(gains),
        },
        "missed_runners": {
            "count": len(missed),
            "gain_median": _median(missed),
            "gain_mean": _mean(missed),
            "gain_sum_per_episode": None if not rows else sum(missed) / len(rows),
        },
        "capital_days_return_idle_cash": _capital_days(
            fair, [row.held_calendar_days for row in rows]
        ),
        "capital_days_return_invested_days": _capital_days(fair, invested_days),
    }


def _trigger_board(rows: Sequence[EpisodeRow], column: str) -> dict[str, Any]:
    trips = [trip for row in rows for trip in row.variants[column][CHOICE_BASIS].trips]
    count = len(trips)
    out_sessions = [float(trip.sessions_out) for trip in trips]
    held = sum(row.held_sessions for row in rows)
    return {
        "count": count,
        "episodes_triggered": sum(1 for row in rows if row.variants[column][CHOICE_BASIS].trips),
        "triggers_per_episode": None if not rows else count / len(rows),
        "reverted_share": None if not count else sum(t.reverted for t in trips) / count,
        "bought_back_on_reversion": sum(t.how == HOW_REVERSION for t in trips),
        "bought_back_after_wait": sum(t.how == HOW_WAIT for t in trips),
        "stayed_out_to_registered_exit": sum(t.how == HOW_STAYED_OUT for t in trips),
        "missed_runner_share": None if not count else sum(t.missed_runner for t in trips) / count,
        "sessions_out_median": _median(out_sessions),
        "sessions_out_mean": _mean(out_sessions),
        "share_of_held_sessions_out": None if not held else sum(out_sessions) / held,
    }


def section_board(rows: Sequence[EpisodeRow], rules: Sequence[SpikeRule]) -> dict[str, Any]:
    return {
        "registered": registered_board(rows),
        "variants": {
            rule.column: {
                "triggers": _trigger_board(rows, rule.column),
                **{basis: _basis_board(rows, rule.column, basis) for basis in COST_BASES},
            }
            for rule in rules
        },
    }


def lab_boards(
    rows: Sequence[EpisodeRow],
    windows: Mapping[str, tuple[str, str]],
    rules: Sequence[SpikeRule] = SPIKE_RULES,
) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for name, (first, last) in windows.items():
        block: dict[str, Any] = {}
        for label, (a, b) in (
            ("whole", (first, last)),
            *zip(("first_half", "second_half"), halves_of(first, last), strict=True),
        ):
            within = [row for row in rows if a <= row.signal_session <= b]
            block[label] = {
                "signal_window": {"first": a, "last": b},
                **section_board(within, rules),
            }
        out[name] = block
    return out


def apply_choice_rule(boards: Mapping[str, Any]) -> dict[str, Any]:
    """Fixed before the lab first ran (owner, 2026-12-02).

    At the stress cost, a variant is eligible when in every half of every window its
    paired mean gain over the registered episode is above zero and its paired median
    is not below zero, and in every whole window more than half its triggers
    reverted (bought back, or ended, below the sale price). A missing or suppressed
    number fails. The pick is the eligible variant with the largest smaller-of-the-
    whole-windows paired mean. No eligible variant means no pick.
    """
    columns: list[str] = []
    for block in boards.values():
        for column in ((block.get("whole") or {}).get("variants")) or {}:
            if column not in columns:
                columns.append(column)
    failed: dict[str, list[str]] = {}
    eligible: list[tuple[float, str]] = []
    for column in columns:
        reasons: list[str] = []
        means: list[float] = []
        for name, block in boards.items():
            for label in ("first_half", "second_half"):
                cell = ((block.get(label) or {}).get("variants") or {}).get(column) or {}
                paired = (cell.get(CHOICE_BASIS) or {}).get("paired") or {}
                mean, median = paired.get("mean_difference"), paired.get("median_difference")
                if mean is None or mean <= 0:
                    reasons.append(f"paired_mean_not_above_zero_{name}_{label}")
                if median is None or median < 0:
                    reasons.append(f"paired_median_below_zero_{name}_{label}")
            whole = ((block.get("whole") or {}).get("variants") or {}).get(column) or {}
            share = (whole.get("triggers") or {}).get("reverted_share")
            if share is None or share <= REVERTED_SHARE_ABOVE:
                reasons.append(f"reverted_share_not_above_half_{name}")
            mean = ((whole.get(CHOICE_BASIS) or {}).get("paired") or {}).get("mean_difference")
            if mean is None:
                reasons.append(f"whole_window_mean_missing_{name}")
            else:
                means.append(float(mean))
        if not reasons and len(means) == len(boards):
            eligible.append((min(means), column))
        else:
            failed[column] = reasons or ["gain_missing"]
    eligible.sort(key=lambda item: (-item[0], item[1]))
    return {
        "basis": CHOICE_BASIS,
        "eligible": [column for _gain, column in eligible],
        "pick": eligible[0][1] if eligible else None,
        "failed": failed,
    }

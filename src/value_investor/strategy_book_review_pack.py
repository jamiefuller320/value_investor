"""Observe-only generator for strategy-book version-review decision packs.

Reads the forward observe store, version-review log, and registration seal.
Does not promote, edit registration, or walk the book. No LLM calls.
"""

from __future__ import annotations

import argparse
import json
import statistics
from collections import defaultdict
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from value_investor.storage import read_json, write_json
from value_investor.strategy_book_observe import (
    _mature_primary,
    capital_days_return,
    entry_week_standard_error,
    period_halves,
)
from value_investor.strategy_book_rules import (
    BENCH_COLUMNS,
    BENCH_MIN_COUNTED,
    BENCH_STANDARD_ERRORS,
    COLUMN_ALTERNATIVE,
    COLUMN_DRAFT,
    COLUMN_LADDER,
    COLUMN_LEAVE_TIER,
    INTERIM_WEEKS,
    REGISTRATION_ID,
    REGISTRATION_STORE_NAME,
    THICKNESS_MAX_PER_ENTRY_WEEK,
    THICKNESS_MIN_COUNTED,
    forward_start_date,
)

SCHEMA_VERSION = 1
CATEGORY = "research"
OPS_DOC = "docs/ops/strategy-book-review-pack.md"
OBSERVE_NAME = "strategy_book_observe.json"
VERSION_REVIEWS_NAME = "strategy_book_version_reviews.json"
STORE_NAME = "strategy_book_review_pack.json"

FINDING_DUE_TITLE = "Strategy book version review due"
FINDING_REFRESHED_TITLE = "Strategy book review pack refreshed"
STORE_FAILED_TITLE = "Strategy book review pack failed"

COMPARISON_COLUMNS: tuple[str, ...] = (
    COLUMN_DRAFT,
    COLUMN_LADDER,
    COLUMN_LEAVE_TIER,
    COLUMN_ALTERNATIVE,
)

_COLUMN_LABELS = {
    COLUMN_DRAFT: "draft_v0_exit",
    COLUMN_LADDER: "ladder_no_deadline",
    COLUMN_LEAVE_TIER: "leave_tier",
    COLUMN_ALTERNATIVE: "alternative",
}


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _iso_day(value: Any) -> date | None:
    text = str(value or "").strip()
    if len(text) < 10:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def _cite(value: Any, *, path: str, key: str) -> dict[str, Any]:
    return {"value": value, "store_path": path, "json_key": key}


def challenger_minus_primary_from_paired_mean(store_mean: float | None) -> float | None:
    """Convert observe ``mean_difference`` (primary minus column) to challenger minus primary."""
    if store_mean is None:
        return None
    return -float(store_mean)


def _pct_points(fraction: float | None) -> float | None:
    if fraction is None:
        return None
    return float(fraction) * 100.0


def _review_id(review_number: int) -> str:
    return f"review-{review_number}"


def _hand_written_pack_path(repo_root: Path, review_number: int) -> Path:
    return repo_root / "docs" / "ops" / f"strategy-book-version-review-{review_number}-pack.md"


def _generated_pack_path(repo_root: Path, review_number: int) -> Path:
    return (
        repo_root
        / "docs"
        / "ops"
        / f"strategy-book-version-review-{review_number}-pack.generated.md"
    )


def _review_completed(reviews: list[Any], review_number: int) -> bool:
    want = _review_id(review_number)
    for row in reviews:
        if not isinstance(row, dict):
            continue
        rid = str(row.get("id") or "").strip()
        if rid == want or rid == str(review_number):
            return bool(str(row.get("completed_at") or "").strip())
        if int(row.get("review_number") or 0) == review_number:
            return bool(str(row.get("completed_at") or "").strip())
    return False


def _last_completed_day(reviews: list[Any]) -> date | None:
    best: date | None = None
    for row in reviews:
        if not isinstance(row, dict):
            continue
        day = _iso_day(row.get("completed_at"))
        if day is None:
            continue
        if best is None or day > best:
            best = day
    return best


def review_due_state(
    *,
    thickness_ready: bool,
    completed_count: int,
    forward_anchor: date,
    last_completed: date | None,
    as_of: date,
    review_completed: bool,
) -> tuple[bool, str | None]:
    """Return (due, trigger)."""
    if review_completed:
        return False, None
    if completed_count == 0:
        if thickness_ready:
            return True, "thickness_gate"
        return False, None
    anchor = last_completed or forward_anchor
    days = (as_of - anchor).days
    if days >= INTERIM_WEEKS * 7:
        return True, "calendar_26_weeks"
    return False, None


def _same_sign(left: float | None, right: float | None) -> bool:
    if left is None or right is None or left == 0 or right == 0:
        return False
    return (left > 0) == (right > 0)


def _mean(values: list[float]) -> float | None:
    if not values:
        return None
    return float(statistics.fmean(values))


def _primary_key(episode: dict[str, Any]) -> tuple[str, str, str]:
    return (
        str(episode.get("market")),
        str(episode.get("ticker")),
        str(episode.get("signal_session")),
    )


def _paired_comparison_pairs(episodes: list[dict[str, Any]], column: str) -> list[dict[str, Any]]:
    primary = {_primary_key(episode): episode for episode in _mature_primary(episodes)}
    pairs: list[dict[str, Any]] = []
    for episode in episodes:
        if episode.get("column") != column or not episode.get("mature"):
            continue
        base = primary.get(_primary_key(episode))
        if base is None:
            continue
        left = base.get("decision_return_floor")
        right = episode.get("decision_return_close")
        if left is None or right is None:
            continue
        diff_cp = float(right) - float(left)
        pairs.append(
            {
                "primary": base,
                "column": episode,
                "diff_challenger_minus_primary": diff_cp,
                "entry_week": str(base.get("entry_week") or ""),
                "provenance_missing": bool(base.get("provenance_missing")),
            }
        )
    return pairs


def _counted_pairs_with_week_cap(pairs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Counted mature pairs: provenance present, at most six per ISO entry week."""
    by_week: dict[str, int] = defaultdict(int)
    counted: list[dict[str, Any]] = []
    for pair in pairs:
        if pair.get("provenance_missing"):
            continue
        week = str(pair.get("entry_week") or "")
        if not week:
            continue
        if by_week[week] >= THICKNESS_MAX_PER_ENTRY_WEEK:
            continue
        by_week[week] += 1
        counted.append(pair)
    return counted


def compute_comparison_promotion_bar(episodes: list[dict[str, Any]], column: str) -> dict[str, Any]:
    """Promotion bar for a paired comparison exit (same bar as bench, on forward pairs)."""
    pairs = _paired_comparison_pairs(episodes, column)
    counted_pairs = _counted_pairs_with_week_cap(pairs)
    counted_n = len(counted_pairs)
    counted_before_cap = sum(1 for p in pairs if not p.get("provenance_missing"))

    diffs = [float(p["diff_challenger_minus_primary"]) for p in counted_pairs]
    mean_cp = _mean(diffs)
    by_week: dict[str, list[float]] = defaultdict(list)
    for pair in counted_pairs:
        by_week[str(pair["entry_week"])].append(float(pair["diff_challenger_minus_primary"]))
    se = entry_week_standard_error(by_week)
    t_stat = None if mean_cp is None or se in (None, 0) else mean_cp / se

    primaries_counted = [p["primary"] for p in counted_pairs]
    first_half, second_half = period_halves(primaries_counted)
    first_keys = {_primary_key(episode) for episode in first_half}
    second_keys = {_primary_key(episode) for episode in second_half}
    first_diffs = [
        float(p["diff_challenger_minus_primary"])
        for p in counted_pairs
        if _primary_key(p["primary"]) in first_keys
    ]
    second_diffs = [
        float(p["diff_challenger_minus_primary"])
        for p in counted_pairs
        if _primary_key(p["primary"]) in second_keys
    ]
    first_diff = _mean(first_diffs)
    second_diff = _mean(second_diffs)
    both_halves = _same_sign(first_diff, second_diff)

    paired_primary = [p["primary"] for p in counted_pairs]
    paired_column = [p["column"] for p in counted_pairs]
    primary_capital = capital_days_return(paired_primary)
    column_capital = capital_days_return(paired_column)
    capital_diff = (
        None
        if primary_capital is None or column_capital is None
        else float(column_capital) - float(primary_capital)
    )

    reasons: list[str] = []
    count_met = counted_n >= BENCH_MIN_COUNTED
    if not count_met:
        reasons.append("counted_mature_below_48")

    difference_met = False
    if mean_cp is None:
        reasons.append("missing_mean_difference")
    elif se is None:
        reasons.append("missing_entry_week_standard_error")
    elif mean_cp <= 0:
        reasons.append("challenger_not_ahead_on_mean")
    elif mean_cp <= BENCH_STANDARD_ERRORS * se:
        reasons.append("difference_below_2_5_standard_errors")
    else:
        difference_met = True

    if first_diff is None or second_diff is None:
        reasons.append("missing_half_period_mean")
        both_halves = False
    elif not both_halves:
        reasons.append("halves_mixed_sign")

    capital_days_met = False
    if capital_diff is None:
        reasons.append("missing_capital_days_difference")
    elif capital_diff < 0:
        reasons.append("capital_days_below_primary")
    else:
        capital_days_met = True

    met = bool(count_met and difference_met and both_halves and capital_days_met)
    if not met and not reasons:
        reasons.append("bar_not_met")

    return {
        "counted_mature": counted_n,
        "paired_n": len(pairs),
        "counted_before_cap": counted_before_cap,
        "mean_challenger_minus_primary": mean_cp,
        "standard_error": se,
        "t_statistic": t_stat,
        "count_met": count_met,
        "difference_met": difference_met,
        "both_halves_same_sign": both_halves,
        "first_half_difference": first_diff,
        "second_half_difference": second_diff,
        "capital_days_difference": capital_diff,
        "capital_days_met": capital_days_met,
        "min_counted": BENCH_MIN_COUNTED,
        "standard_errors_required": BENCH_STANDARD_ERRORS,
        "met": met,
        "fail_reasons": [] if met else reasons,
    }


def _comparison_promotion_bar_cited(
    bar: dict[str, Any],
    *,
    column: str,
    observe_path: str,
) -> dict[str, Any]:
    base = f"comparison_promotion_bar.{column}"
    return {
        "counted_mature": _cite(
            bar.get("counted_mature"), path=observe_path, key=f"{base}.counted_mature"
        ),
        "paired_n": _cite(bar.get("paired_n"), path=observe_path, key=f"{base}.paired_n"),
        "counted_before_cap": _cite(
            bar.get("counted_before_cap"), path=observe_path, key=f"{base}.counted_before_cap"
        ),
        "t_statistic": _cite(bar.get("t_statistic"), path=observe_path, key=f"{base}.t_statistic"),
        "mean_challenger_minus_primary": _cite(
            bar.get("mean_challenger_minus_primary"),
            path=observe_path,
            key=f"{base}.mean_challenger_minus_primary",
        ),
        "mean_challenger_minus_primary_pct_points": _cite(
            _pct_points(_finite(bar.get("mean_challenger_minus_primary"))),
            path=observe_path,
            key=f"{base}.mean_challenger_minus_primary",
        ),
        "standard_error": _cite(
            bar.get("standard_error"), path=observe_path, key=f"{base}.standard_error"
        ),
        "count_met": _cite(bar.get("count_met"), path=observe_path, key=f"{base}.count_met"),
        "difference_met": _cite(
            bar.get("difference_met"), path=observe_path, key=f"{base}.difference_met"
        ),
        "both_halves_same_sign": _cite(
            bar.get("both_halves_same_sign"), path=observe_path, key=f"{base}.both_halves_same_sign"
        ),
        "first_half_difference": _cite(
            bar.get("first_half_difference"), path=observe_path, key=f"{base}.first_half_difference"
        ),
        "second_half_difference": _cite(
            bar.get("second_half_difference"),
            path=observe_path,
            key=f"{base}.second_half_difference",
        ),
        "capital_days_difference": _cite(
            bar.get("capital_days_difference"),
            path=observe_path,
            key=f"{base}.capital_days_difference",
        ),
        "capital_days_met": _cite(
            bar.get("capital_days_met"), path=observe_path, key=f"{base}.capital_days_met"
        ),
        "met": _cite(bar.get("met"), path=observe_path, key=f"{base}.met"),
        "fail_reasons": bar.get("fail_reasons")
        if isinstance(bar.get("fail_reasons"), list)
        else [],
        "min_counted": BENCH_MIN_COUNTED,
        "standard_errors_required": BENCH_STANDARD_ERRORS,
    }


def _paired_comparison_row(
    paired: dict[str, Any],
    *,
    column: str,
    observe_path: str,
    promotion_bar: dict[str, Any] | None = None,
) -> dict[str, Any]:
    base = f"boards.paired_exits.{column}"
    mean_cp = challenger_minus_primary_from_paired_mean(_finite(paired.get("mean_difference")))
    med_cp = challenger_minus_primary_from_paired_mean(_finite(paired.get("median_difference")))
    share_primary = paired.get("share_primary_better")
    share_challenger = None if share_primary is None else 1.0 - float(share_primary)
    return {
        "column": column,
        "label": _COLUMN_LABELS.get(column, column),
        "paired_n": _cite(paired.get("n"), path=observe_path, key=f"{base}.n"),
        "mean_difference_challenger_minus_primary": _cite(
            mean_cp,
            path=observe_path,
            key=f"{base}.mean_difference",
        ),
        "mean_difference_challenger_minus_primary_pct_points": _cite(
            _pct_points(mean_cp),
            path=observe_path,
            key=f"{base}.mean_difference",
        ),
        "median_difference_challenger_minus_primary": _cite(
            med_cp,
            path=observe_path,
            key=f"{base}.median_difference",
        ),
        "entry_week_standard_error": _cite(
            paired.get("standard_error"),
            path=observe_path,
            key=f"{base}.standard_error",
        ),
        "share_challenger_wins": _cite(
            share_challenger, path=observe_path, key=f"{base}.share_primary_better"
        ),
        "primary_capital_days_return": _cite(
            paired.get("primary_capital_days_return"),
            path=observe_path,
            key=f"{base}.primary_capital_days_return",
        ),
        "challenger_capital_days_return": _cite(
            paired.get("column_capital_days_return"),
            path=observe_path,
            key=f"{base}.column_capital_days_return",
        ),
        "capital_days_difference_challenger_minus_primary": _cite(
            paired.get("capital_days_difference"),
            path=observe_path,
            key=f"{base}.capital_days_difference",
        ),
        "capital_days_difference_sign": _cite(
            paired.get("capital_days_difference_sign"),
            path=observe_path,
            key=f"{base}.capital_days_difference_sign",
        ),
        "unlaunched_capital_share": _cite(
            paired.get("unlaunched_capital_share"),
            path=observe_path,
            key=f"{base}.unlaunched_capital_share",
        ),
        "promotion_bar": _comparison_promotion_bar_cited(
            promotion_bar, column=column, observe_path=observe_path
        )
        if promotion_bar
        else {
            "met": _cite(False, path=observe_path, key=f"comparison_promotion_bar.{column}.met"),
            "fail_reasons": ["missing_episodes_for_bar"],
        },
    }


def _bar_fail_reasons_bench(bar: dict[str, Any]) -> list[str]:
    reasons: list[str] = []
    if not bar.get("count_met"):
        reasons.append("counted_mature_below_48")
    if not bar.get("difference_met"):
        reasons.append("difference_below_2_5_standard_errors")
    if not bar.get("both_halves_same_sign"):
        reasons.append("halves_mixed_sign")
    if not bar.get("capital_days_met"):
        reasons.append("capital_days_below_primary")
    return reasons or ["bench_bar_not_met"]


def _finite(value: Any) -> float | None:
    if value is None:
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    if out != out:  # NaN
        return None
    return out


def _bench_row(
    column: str,
    row: dict[str, Any],
    *,
    observe_path: str,
) -> dict[str, Any]:
    base = f"boards.bench.{column}"
    bar = row.get("promotion_bar") if isinstance(row.get("promotion_bar"), dict) else {}
    diff = _finite(row.get("mean_difference"))
    err = _finite(row.get("standard_error"))
    t_stat = None if diff is None or not err else diff / err
    return {
        "column": column,
        "kept_counted_mature": _cite(
            row.get("counted_mature"),
            path=observe_path,
            key=f"{base}.counted_mature",
        ),
        "mean_difference_challenger_minus_primary": _cite(
            diff,
            path=observe_path,
            key=f"{base}.mean_difference",
        ),
        "mean_difference_challenger_minus_primary_pct_points": _cite(
            _pct_points(diff),
            path=observe_path,
            key=f"{base}.mean_difference",
        ),
        "entry_week_standard_error": _cite(
            err,
            path=observe_path,
            key=f"{base}.standard_error",
        ),
        "t_statistic": _cite(t_stat, path=observe_path, key=f"{base}.standard_error"),
        "promotion_bar": {
            "met": _cite(bar.get("met"), path=observe_path, key=f"{base}.promotion_bar.met"),
            "fail_reasons": [] if bar.get("met") else _bar_fail_reasons_bench(bar),
            "t_statistic": _cite(t_stat, path=observe_path, key=f"{base}.standard_error"),
            "count_met": _cite(
                bar.get("count_met"), path=observe_path, key=f"{base}.promotion_bar.count_met"
            ),
            "difference_met": _cite(
                bar.get("difference_met"),
                path=observe_path,
                key=f"{base}.promotion_bar.difference_met",
            ),
            "both_halves_same_sign": _cite(
                bar.get("both_halves_same_sign"),
                path=observe_path,
                key=f"{base}.promotion_bar.both_halves_same_sign",
            ),
            "first_half_difference": _cite(
                bar.get("first_half_difference"),
                path=observe_path,
                key=f"{base}.promotion_bar.first_half_difference",
            ),
            "second_half_difference": _cite(
                bar.get("second_half_difference"),
                path=observe_path,
                key=f"{base}.promotion_bar.second_half_difference",
            ),
            "capital_days_met": _cite(
                bar.get("capital_days_met"),
                path=observe_path,
                key=f"{base}.promotion_bar.capital_days_met",
            ),
            "kept_capital_days": _cite(
                bar.get("kept_capital_days"),
                path=observe_path,
                key=f"{base}.promotion_bar.kept_capital_days",
            ),
            "primary_capital_days": _cite(
                bar.get("primary_capital_days"),
                path=observe_path,
                key=f"{base}.promotion_bar.primary_capital_days",
            ),
            "standard_errors_required": BENCH_STANDARD_ERRORS,
        },
    }


def _shortlist_entry_from_bench(column: str, row: dict[str, Any]) -> dict[str, Any] | None:
    bar = row.get("promotion_bar") if isinstance(row.get("promotion_bar"), dict) else {}
    if not bar.get("met"):
        return None
    diff = _finite(row.get("mean_difference"))
    err = _finite(row.get("standard_error"))
    t_stat = None if diff is None or err in (None, 0) else diff / err
    if t_stat is None:
        return None
    return {
        "kind": "bench",
        "column": column,
        "t_statistic": t_stat,
        "counted_n": row.get("counted_mature"),
        "capital_days_difference": None,
        "both_halves_same_sign": bar.get("both_halves_same_sign"),
        "promotion_bar_met": True,
        "fail_reasons": [],
        "source": {
            "store_path": "docs/data/strategy_book_observe.json",
            "json_key": f"boards.bench.{column}.promotion_bar",
        },
    }


def _shortlist_entry_from_comparison(column: str, bar: dict[str, Any]) -> dict[str, Any] | None:
    if not bar.get("met"):
        return None
    t_stat = _finite(bar.get("t_statistic"))
    if t_stat is None:
        return None
    return {
        "kind": "comparison_exit",
        "column": column,
        "t_statistic": t_stat,
        "counted_n": bar.get("counted_mature"),
        "capital_days_difference": bar.get("capital_days_difference"),
        "both_halves_same_sign": bar.get("both_halves_same_sign"),
        "promotion_bar_met": True,
        "fail_reasons": [],
        "source": {
            "store_path": "docs/data/strategy_book_observe.json",
            "json_key": f"comparison_promotion_bar.{column}",
        },
    }


def _shortlist(
    bench: dict[str, Any],
    comparison_bars: dict[str, dict[str, Any]],
    *,
    observe_path: str,
) -> dict[str, Any]:
    ranked: list[tuple[float, str, str, dict[str, Any]]] = []
    for column in BENCH_COLUMNS:
        row = bench.get(column)
        if not isinstance(row, dict):
            continue
        entry = _shortlist_entry_from_bench(column, row)
        if entry is None:
            continue
        ranked.append((float(entry["t_statistic"]), column, "bench", entry))
    for column, bar in comparison_bars.items():
        if not isinstance(bar, dict):
            continue
        entry = _shortlist_entry_from_comparison(column, bar)
        if entry is None:
            continue
        ranked.append((float(entry["t_statistic"]), column, "comparison_exit", entry))
    ranked.sort(key=lambda item: (-item[0], item[1]))
    candidates = [entry for _t, _col, _kind, entry in ranked]
    if not candidates:
        return {
            "recommended": None,
            "recommended_kind": None,
            "message": "no promotion recommended",
            "candidates": [],
        }
    best = candidates[0]
    return {
        "recommended": best["column"],
        "recommended_kind": best["kind"],
        "message": (
            f"recommend {best['kind']} {best['column']!r} "
            f"(t={best['t_statistic']:.4g}, promotion bar met)"
        ),
        "candidates": candidates,
    }


def build_review_pack(
    repo_root: Path,
    now: datetime | None = None,
) -> tuple[dict[str, Any], str]:
    """Build the pack payload and markdown. Does not persist."""
    root = Path(repo_root)
    moment = now or _utcnow()
    as_of = moment.date()
    data = root / "docs" / "data"
    observe_path = f"docs/data/{OBSERVE_NAME}"
    version_path = f"docs/data/{VERSION_REVIEWS_NAME}"
    registration_path = f"docs/data/{REGISTRATION_STORE_NAME}"

    observe_file = data / OBSERVE_NAME
    version_file = data / VERSION_REVIEWS_NAME
    registration_file = data / REGISTRATION_STORE_NAME

    registration: dict[str, Any] = {}
    if registration_file.is_file():
        raw = read_json(registration_file)
        registration = raw if isinstance(raw, dict) else {}

    version_log: dict[str, Any] = {}
    if version_file.is_file():
        raw = read_json(version_file)
        version_log = raw if isinstance(raw, dict) else {}

    reviews = version_log.get("reviews") if isinstance(version_log.get("reviews"), list) else []
    completed_count = int(version_log.get("completed_count") or 0)
    review_number = completed_count + 1
    review_completed = _review_completed(reviews, review_number)

    forward_anchor = forward_start_date(registration_file, decision=as_of)
    last_completed = _last_completed_day(reviews)

    boards: dict[str, Any] = {}
    episodes: list[dict[str, Any]] = []
    observe_status = "missing"
    if observe_file.is_file():
        raw = read_json(observe_file)
        if isinstance(raw, dict):
            observe_status = "ok"
            boards = raw.get("boards") if isinstance(raw.get("boards"), dict) else {}
            if isinstance(raw.get("episodes"), list):
                episodes = [row for row in raw["episodes"] if isinstance(row, dict)]

    gate = boards.get("thickness_gate") if isinstance(boards.get("thickness_gate"), dict) else {}
    thickness_ready = bool(gate.get("ready"))
    counted = int(gate.get("counted") or 0)
    due, trigger = review_due_state(
        thickness_ready=thickness_ready,
        completed_count=completed_count,
        forward_anchor=forward_anchor,
        last_completed=last_completed,
        as_of=as_of,
        review_completed=review_completed,
    )

    paired_all = boards.get("paired_exits") if isinstance(boards.get("paired_exits"), dict) else {}
    bench_all = boards.get("bench") if isinstance(boards.get("bench"), dict) else {}
    capital_view = (
        boards.get("capital_view") if isinstance(boards.get("capital_view"), dict) else {}
    )

    comparison_bars: dict[str, dict[str, Any]] = {}
    for column in COMPARISON_COLUMNS:
        if episodes:
            comparison_bars[column] = compute_comparison_promotion_bar(episodes, column)
        else:
            comparison_bars[column] = {
                "met": False,
                "fail_reasons": ["missing_episodes_for_bar"],
            }

    comparison_rows = []
    for column in COMPARISON_COLUMNS:
        paired = paired_all.get(column)
        bar = comparison_bars.get(column)
        if isinstance(paired, dict):
            comparison_rows.append(
                _paired_comparison_row(
                    paired,
                    column=column,
                    observe_path=observe_path,
                    promotion_bar=bar if isinstance(bar, dict) and episodes else None,
                )
            )

    bench_rows = []
    for column in BENCH_COLUMNS:
        row = bench_all.get(column)
        if isinstance(row, dict):
            bench_rows.append(_bench_row(column, row, observe_path=observe_path))

    shortlist = _shortlist(bench_all, comparison_bars, observe_path=observe_path)

    pack: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "generated_at": moment.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "doc": OPS_DOC,
        "influences_live": False,
        "registration_id": _cite(
            registration.get("registration_id") or REGISTRATION_ID,
            path=registration_path,
            key="registration_id",
        ),
        "review": {
            "id": _review_id(review_number),
            "number": review_number,
            "due": due,
            "trigger": trigger,
            "completed_in_log": review_completed,
            "version_log_path": version_path,
        },
        "observe_status": observe_status,
        "thickness_gate": {
            "ready": _cite(thickness_ready, path=observe_path, key="boards.thickness_gate.ready"),
            "counted": _cite(counted, path=observe_path, key="boards.thickness_gate.counted"),
            "min_counted": THICKNESS_MIN_COUNTED,
            "mature_episodes": _cite(
                gate.get("mature_episodes"),
                path=observe_path,
                key="boards.thickness_gate.mature_episodes",
            ),
            "span_sessions": _cite(
                gate.get("span_sessions"),
                path=observe_path,
                key="boards.thickness_gate.span_sessions",
            ),
        },
        "timing": {
            "forward_start": forward_anchor.isoformat(),
            "last_review_completed": last_completed.isoformat() if last_completed else None,
            "calendar_weeks": INTERIM_WEEKS,
        },
        "comparison_columns": comparison_rows,
        "comparison_promotion_bars": {
            column: _comparison_promotion_bar_cited(bar, column=column, observe_path=observe_path)
            for column, bar in comparison_bars.items()
            if isinstance(bar, dict)
        },
        "bench_challengers": bench_rows,
        "capital_view_primary": {
            "unlaunched_capital_share": _cite(
                capital_view.get("unlaunched_capital_share"),
                path=observe_path,
                key="boards.capital_view.unlaunched_capital_share",
            ),
            "capital_days_return": _cite(
                capital_view.get("capital_days_return"),
                path=observe_path,
                key="boards.capital_view.capital_days_return",
            ),
        },
        "shortlist": shortlist,
        "sign_convention": {
            "paired_exits_mean_difference": "store is primary_minus_challenger; pack converts to challenger_minus_primary",
            "paired_exits_capital_days_difference": "store is column_minus_primary (share_primary_better inverted for challenger wins)",
            "bench_mean_difference": "kept_minus_all_primary (positive means filter kept better)",
        },
    }

    markdown = render_review_pack_markdown(pack)
    return pack, markdown


def render_review_pack_markdown(pack: dict[str, Any]) -> str:
    review = pack.get("review") if isinstance(pack.get("review"), dict) else {}
    reg = pack.get("registration_id") if isinstance(pack.get("registration_id"), dict) else {}
    thick = pack.get("thickness_gate") if isinstance(pack.get("thickness_gate"), dict) else {}
    shortlist = pack.get("shortlist") if isinstance(pack.get("shortlist"), dict) else {}

    lines = [
        f"# Strategy book version review {review.get('number')} pack (generated)",
        "",
        "**Observe-only.** This file does not promote, edit registration, or change fills.",
        "",
        f"**Registration:** `{reg.get('value')}` ({reg.get('store_path')} → `{reg.get('json_key')}`).",
        f"**Review id:** `{review.get('id')}`. **Due:** {review.get('due')}. "
        f"**Trigger:** {review.get('trigger') or 'none'}.",
        "",
        "## Thickness gate",
        "",
        f"- Counted mature episodes: **{thick.get('counted', {}).get('value')}** "
        f"(need {thick.get('min_counted')}; "
        f"store `{thick.get('counted', {}).get('json_key')}`).",
        f"- Ready: **{thick.get('ready', {}).get('value')}**.",
        "",
        "## Paired comparison columns (challenger minus primary)",
        "",
        "Store `mean_difference` is primary minus challenger; figures below flip that sign.",
        "Percents are percentage points on fair-cost episode return.",
        "",
        "| Column | Paired n | Counted | Mean Δ (pp) | SE | t | Bar met | Halves | Cap Δ | Reason |",
        "|---|---:|---:|---:|---:|---:|---|---|---|---|",
    ]

    for row in pack.get("comparison_columns") or []:
        if not isinstance(row, dict):
            continue
        mean_pp = row.get("mean_difference_challenger_minus_primary_pct_points", {}).get("value")
        bar = row.get("promotion_bar") if isinstance(row.get("promotion_bar"), dict) else {}
        reasons = bar.get("fail_reasons") if isinstance(bar.get("fail_reasons"), list) else []
        lines.append(
            f"| {row.get('label')} | "
            f"{row.get('paired_n', {}).get('value')} | "
            f"{bar.get('counted_mature', {}).get('value')} | "
            f"{_fmt(mean_pp)} | "
            f"{_fmt(bar.get('standard_error', {}).get('value'))} | "
            f"{_fmt(bar.get('t_statistic', {}).get('value'))} | "
            f"{bar.get('met', {}).get('value')} | "
            f"{bar.get('both_halves_same_sign', {}).get('value')} | "
            f"{_fmt(bar.get('capital_days_difference', {}).get('value'))} | "
            f"{', '.join(str(r) for r in reasons) or '—'} |"
        )

    lines.extend(
        [
            "",
            "## Bench challengers (filter kept minus all primary)",
            "",
            f"Promotion bar: {BENCH_STANDARD_ERRORS} entry-week standard errors, both halves same sign, "
            "capital-days not worse than primary (`boards.bench.<column>.promotion_bar`).",
            "",
            "| Column | Counted mature | Mean Δ (pp) | SE | t | Bar met | Both halves | Cap-days met | Reasons |",
            "|---|---:|---:|---:|---:|---|---|---|---|",
        ]
    )

    for row in pack.get("bench_challengers") or []:
        if not isinstance(row, dict):
            continue
        bar = row.get("promotion_bar") if isinstance(row.get("promotion_bar"), dict) else {}
        reasons = bar.get("fail_reasons") if isinstance(bar.get("fail_reasons"), list) else []
        lines.append(
            f"| {row.get('column')} | "
            f"{row.get('kept_counted_mature', {}).get('value')} | "
            f"{_fmt(row.get('mean_difference_challenger_minus_primary_pct_points', {}).get('value'))} | "
            f"{_fmt(row.get('entry_week_standard_error', {}).get('value'))} | "
            f"{_fmt(bar.get('t_statistic', {}).get('value'))} | "
            f"{bar.get('met', {}).get('value')} | "
            f"{bar.get('both_halves_same_sign', {}).get('value')} | "
            f"{bar.get('capital_days_met', {}).get('value')} | "
            f"{', '.join(str(r) for r in reasons) or '—'} |"
        )

    rec = shortlist.get("recommended")
    rec_kind = shortlist.get("recommended_kind")
    msg = shortlist.get("message") or "no promotion recommended"
    lines.extend(
        [
            "",
            "## Promotion shortlist",
            "",
            "| Kind | Column | t | Counted n | Cap-days Δ | Halves OK |",
            "|---|---|---:|---:|---:|---|",
        ]
    )
    for cand in shortlist.get("candidates") or []:
        if not isinstance(cand, dict):
            continue
        lines.append(
            f"| {cand.get('kind')} | {cand.get('column')} | "
            f"{_fmt(cand.get('t_statistic'))} | {cand.get('counted_n')} | "
            f"{_fmt(cand.get('capital_days_difference'))} | {cand.get('both_halves_same_sign')} |"
        )
    lines.extend(
        [
            "",
            f"**{msg}**" + (f" → `{rec_kind}` `{rec}`" if rec else ""),
            "",
            "## Owner decision",
            "",
            "Read this pack and the cited stores. Log the outcome in "
            "`docs/data/strategy_book_version_reviews.json` when complete. "
            "Promote at most one change into a new `registration_id`, or none.",
            "",
            "**Date:** _______________",
            "",
            "**Decision:**",
            "",
            "- [ ] Keep current primary (`registration_id` unchanged)",
            "- [ ] Promote one bench challenger that met its bar",
            "- [ ] Other single sealed change (describe): _______________",
            "",
            "**Owner signature / note:** _______________",
            "",
        ]
    )
    return "\n".join(lines)


def _fmt(value: Any) -> str:
    if value is None:
        return "—"
    if isinstance(value, float):
        return f"{value:.4g}"
    return str(value)


def _fmt_pct(share: Any) -> str:
    if share is None:
        return "—"
    return f"{float(share) * 100:.1f}%"


def refresh_strategy_book_review_pack(
    *,
    repo_root: Path | None = None,
    now: datetime | None = None,
    persist: bool = True,
) -> dict[str, Any]:
    root = Path(repo_root or Path("."))
    pack, markdown = build_review_pack(root, now=now)
    review = pack.get("review") if isinstance(pack.get("review"), dict) else {}
    review_number = int(review.get("number") or 1)
    store_path = root / "docs" / "data" / STORE_NAME
    generated_path = _generated_pack_path(root, review_number)
    hand_path = _hand_written_pack_path(root, review_number)

    pack["paths"] = {
        "store": f"docs/data/{STORE_NAME}",
        "generated_pack": str(generated_path.relative_to(root)),
        "hand_written_pack": str(hand_path.relative_to(root)),
    }
    written_generated = False
    skip_reason = None
    if persist:
        write_json(store_path, pack)
        if review.get("due") and not review.get("completed_in_log"):
            if hand_path.is_file():
                skip_reason = "hand_written_pack_exists"
            elif generated_path.is_file():
                skip_reason = "generated_pack_exists"
            else:
                generated_path.parent.mkdir(parents=True, exist_ok=True)
                generated_path.write_text(markdown, encoding="utf-8")
                written_generated = True
        elif not review.get("due"):
            skip_reason = "not_due"
        elif review.get("completed_in_log"):
            skip_reason = "review_already_logged"
    pack["generated_markdown_written"] = written_generated
    pack["generated_markdown_skip_reason"] = skip_reason
    if persist and written_generated:
        write_json(store_path, pack)
    return pack


def ops_findings_from_strategy_book_review_pack(
    payload: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    if not isinstance(payload, dict):
        return [
            {
                "severity": "warn",
                "category": CATEGORY,
                "title": STORE_FAILED_TITLE,
                "summary": "Pack payload was empty. Fail closed.",
                "auto_fixable": False,
            }
        ]
    if payload.get("observe_status") == "missing":
        return [
            {
                "severity": "warn",
                "category": CATEGORY,
                "title": STORE_FAILED_TITLE,
                "summary": (
                    "Strategy book observe store is missing; the review pack cannot "
                    "read forward evidence. Fail closed."
                ),
                "auto_fixable": False,
            }
        ]
    review = payload.get("review") if isinstance(payload.get("review"), dict) else {}
    paths = payload.get("paths") if isinstance(payload.get("paths"), dict) else {}
    gen = (
        paths.get("generated_pack")
        or f"docs/ops/strategy-book-version-review-{review.get('number')}-pack.generated.md"
    )
    store = paths.get("store") or f"docs/data/{STORE_NAME}"
    thick = payload.get("thickness_gate") if isinstance(payload.get("thickness_gate"), dict) else {}
    counted = thick.get("counted", {}).get("value")
    trigger = review.get("trigger") or "none"

    if review.get("due") and not review.get("completed_in_log"):
        return [
            {
                "severity": "warn",
                "category": CATEGORY,
                "title": FINDING_DUE_TITLE,
                "summary": (
                    f"Version review {review.get('id')} is due (trigger={trigger}; "
                    f"counted={counted}). Read {gen} and {store}. "
                    "Promote at most one change. influences_live=false."
                ),
                "auto_fixable": False,
            }
        ]

    return [
        {
            "severity": "info",
            "category": CATEGORY,
            "title": FINDING_REFRESHED_TITLE,
            "summary": (
                f"Review pack store refreshed (due={review.get('due')}; trigger={trigger}; "
                f"counted={counted}). Store: {store}. influences_live=false."
            ),
            "auto_fixable": False,
        }
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="ftse-strategy-book-review-pack",
        description="Refresh the strategy-book version-review pack (observe-only).",
    )
    parser.add_argument("--repo-root", type=Path, default=Path())
    parser.add_argument("--no-persist", action="store_true")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--print-markdown", action="store_true")
    args = parser.parse_args(argv)
    payload = refresh_strategy_book_review_pack(
        repo_root=args.repo_root,
        persist=not args.no_persist,
    )
    if args.print_markdown:
        _, md = build_review_pack(args.repo_root)
        print(md)
    elif args.json:
        brief = {
            "due": (payload.get("review") or {}).get("due"),
            "trigger": (payload.get("review") or {}).get("trigger"),
            "path": payload.get("paths", {}).get("store"),
            "influences_live": False,
        }
        print(json.dumps(brief, indent=2, sort_keys=True))
    else:
        review = payload.get("review") or {}
        thick = payload.get("thickness_gate") or {}
        print(
            f"strategy book review pack: due={review.get('due')} "
            f"trigger={review.get('trigger')} counted={thick.get('counted', {}).get('value')}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

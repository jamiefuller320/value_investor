"""Observe-only sequential promotion/futility bounds for strategy-book challengers.

Reads the forward observe store. Does not walk the book, promote, or influence live.
"""

from __future__ import annotations

import argparse
import statistics
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from value_investor.storage import read_json, write_json
from value_investor.strategy_book_observe import (
    _decision_values,
    _mature_primary,
    capital_days_return,
    entry_week_standard_error,
    period_halves,
)
from value_investor.strategy_book_review_pack import (
    COMPARISON_COLUMNS,
    _counted_pairs_with_week_cap,
    _mean,
    _paired_comparison_pairs,
    _same_sign,
    compute_comparison_promotion_bar,
)
from value_investor.strategy_book_rules import (
    BENCH_COLUMNS,
    BENCH_MIN_COUNTED,
    REGISTRATION_ID,
    REGISTRATION_STORE_NAME,
)
from value_investor.strategy_book_sequential_bounds_math import (
    ALPHA_GENTLE,
    ALPHA_LARGE,
    PromotionTier,
    sequential_boundary_trace,
    winsorize_episode_return,
)

SCHEMA_VERSION = 1
CATEGORY = "research"
STORE_NAME = "strategy_book_sequential_bounds.json"
OBSERVE_NAME = "strategy_book_observe.json"
OPS_DOC = "docs/ops/ops-monitor.md"

# Columns tagged gentle at seal (PR6+); until then default large for all.
GENTLE_TIER_COLUMNS: frozenset[str] = frozenset()

TITLE_REFRESHED = "Strategy book sequential bounds refreshed"
TITLE_FAILED = "Strategy book sequential bounds failed"
TITLE_PROMOTION = "Strategy book sequential promotion boundary crossed"
TITLE_FUTILITY = "Strategy book bench futility boundary crossed"


def _utcnow() -> datetime:
    return datetime.now(UTC)


def promotion_tier_for_column(column: str) -> PromotionTier:
    return "gentle" if column in GENTLE_TIER_COLUMNS else "large"


def _block_means_from_counted_pairs(
    counted_pairs: list[dict[str, Any]],
    *,
    value_key: str = "diff_challenger_minus_primary",
) -> list[float]:
    by_week: dict[str, list[float]] = defaultdict(list)
    for pair in counted_pairs:
        week = str(pair.get("entry_week") or "")
        if not week:
            continue
        by_week[week].append(winsorize_episode_return(float(pair[value_key])))
    weeks = sorted(by_week)
    return [float(statistics.fmean(by_week[w])) for w in weeks]


def _bench_filter_block_means(episodes: list[dict[str, Any]], column: str) -> list[float]:
    primary = _mature_primary(episodes)
    counted_primary = [episode for episode in primary if not episode.get("provenance_missing")]
    by_week: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for episode in counted_primary:
        week = str(episode.get("entry_week") or "")
        if not week:
            continue
        if len(by_week[week]) >= 6:
            continue
        by_week[week].append(episode)
    blocks: list[float] = []
    for week in sorted(by_week):
        rows = by_week[week]
        all_returns = [
            winsorize_episode_return(float(v))
            for v in _decision_values(rows, "decision_return_floor")
            if v is not None
        ]
        kept_returns = [
            winsorize_episode_return(float(v))
            for v in _decision_values(
                [ep for ep in rows if (ep.get("bench") or {}).get(column)],
                "decision_return_floor",
            )
            if v is not None
        ]
        all_mean = _mean(all_returns)
        kept_mean = _mean(kept_returns)
        if all_mean is None or kept_mean is None:
            continue
        blocks.append(kept_mean - all_mean)
    return blocks


def _hard_gates_bench_filter(episodes: list[dict[str, Any]], column: str) -> dict[str, Any]:
    primary = _mature_primary(episodes)
    counted_primary = [episode for episode in primary if not episode.get("provenance_missing")]
    kept_counted = [
        episode
        for episode in counted_primary
        if (episode.get("bench") or {}).get(column)
    ]
    first_half, second_half = period_halves(counted_primary)
    first_diff = _mean(
        _decision_values(
            [ep for ep in first_half if (ep.get("bench") or {}).get(column)],
            "decision_return_floor",
        )
    )
    all_first = _mean(_decision_values(first_half, "decision_return_floor"))
    second_diff = _mean(
        _decision_values(
            [ep for ep in second_half if (ep.get("bench") or {}).get(column)],
            "decision_return_floor",
        )
    )
    all_second = _mean(_decision_values(second_half, "decision_return_floor"))
    half_contrast_first = None if first_diff is None or all_first is None else first_diff - all_first
    half_contrast_second = (
        None if second_diff is None or all_second is None else second_diff - all_second
    )
    both_halves = _same_sign(half_contrast_first, half_contrast_second)
    kept_capital = capital_days_return(kept_counted)
    primary_capital = capital_days_return(counted_primary)
    capital_days_met = bool(
        kept_capital is not None
        and primary_capital is not None
        and kept_capital >= primary_capital
    )
    count_met = len(kept_counted) >= BENCH_MIN_COUNTED
    return {
        "counted_mature": len(kept_counted),
        "count_met": count_met,
        "both_halves_same_sign": both_halves,
        "first_half_difference": half_contrast_first,
        "second_half_difference": half_contrast_second,
        "capital_days_met": capital_days_met,
        "kept_capital_days": kept_capital,
        "primary_capital_days": primary_capital,
        "met": bool(count_met and both_halves and capital_days_met),
    }


def _implied_se_factor(mean_diff_fraction: float | None, entry_week_se: float | None) -> float | None:
    if mean_diff_fraction is None or entry_week_se in (None, 0):
        return None
    if mean_diff_fraction <= 0:
        return None
    return float(mean_diff_fraction) / float(entry_week_se)


def _filter_mean_and_se(
    episodes: list[dict[str, Any]], column: str
) -> tuple[float | None, float | None, int]:
    primary = _mature_primary(episodes)
    counted_primary = [episode for episode in primary if not episode.get("provenance_missing")]
    by_week_cap: dict[str, int] = defaultdict(int)
    capped: list[dict[str, Any]] = []
    for episode in counted_primary:
        week = str(episode.get("entry_week") or "")
        if not week or by_week_cap[week] >= 6:
            continue
        by_week_cap[week] += 1
        capped.append(episode)
    kept_returns = _decision_values(
        [ep for ep in capped if (ep.get("bench") or {}).get(column)],
        "decision_return_floor",
    )
    all_returns = _decision_values(capped, "decision_return_floor")
    kept_mean = _mean(kept_returns)
    all_mean = _mean(all_returns)
    difference = None if kept_mean is None or all_mean is None else kept_mean - all_mean
    by_week: dict[str, list[float]] = defaultdict(list)
    for week in sorted({str(ep.get("entry_week") or "") for ep in capped}):
        week_rows = [ep for ep in capped if str(ep.get("entry_week") or "") == week]
        am = _mean(_decision_values(week_rows, "decision_return_floor"))
        km = _mean(
            _decision_values(
                [ep for ep in week_rows if (ep.get("bench") or {}).get(column)],
                "decision_return_floor",
            )
        )
        if am is not None and km is not None:
            by_week[week].append(km - am)
    se = entry_week_standard_error(by_week)
    return difference, se, len(kept_returns)


def score_column(episodes: list[dict[str, Any]], column: str, *, kind: str) -> dict[str, Any]:
    tier = promotion_tier_for_column(column)
    if kind == "comparison":
        promotion_bar = compute_comparison_promotion_bar(episodes, column)
        pairs = _paired_comparison_pairs(episodes, column)
        counted_pairs = _counted_pairs_with_week_cap(pairs)
        block_means = _block_means_from_counted_pairs(counted_pairs)
        mean_diff = promotion_bar.get("mean_challenger_minus_primary")
        entry_se = promotion_bar.get("standard_error")
        hard_gates = {
            "counted_mature": promotion_bar.get("counted_mature"),
            "count_met": promotion_bar.get("count_met"),
            "both_halves_same_sign": promotion_bar.get("both_halves_same_sign"),
            "first_half_difference": promotion_bar.get("first_half_difference"),
            "second_half_difference": promotion_bar.get("second_half_difference"),
            "capital_days_met": promotion_bar.get("capital_days_met"),
            "capital_days_difference": promotion_bar.get("capital_days_difference"),
            "fixed_horizon_promotion_bar_met": promotion_bar.get("met"),
            "met": promotion_bar.get("met"),
        }
    else:
        block_means = _bench_filter_block_means(episodes, column)
        mean_diff, entry_se, _kept_n = _filter_mean_and_se(episodes, column)
        hard_gates = _hard_gates_bench_filter(episodes, column)

    seq = sequential_boundary_trace(block_means, tier=tier)
    implied_se = _implied_se_factor(
        float(mean_diff) if mean_diff is not None else None,
        float(entry_se) if entry_se is not None else None,
    )
    return {
        "column": column,
        "kind": kind,
        "promotion_tier": tier,
        "block_count": len(block_means),
        "block_means": block_means,
        "counted_mature": hard_gates.get("counted_mature"),
        "mean_challenger_minus_primary": mean_diff,
        "entry_week_standard_error": entry_se,
        "implied_se_factor_at_count": implied_se,
        "sequential": seq,
        "hard_gates": hard_gates,
        "promotion_candidate_sequential_only": bool(seq["promotion_boundary_crossed"]),
        "would_promote_with_hard_gates": bool(
            seq["promotion_boundary_crossed"] and hard_gates.get("met")
        ),
    }


def build_sequential_bounds_payload(
    *,
    repo_root: Path,
    now: datetime | None = None,
) -> dict[str, Any]:
    moment = now or _utcnow()
    observe_path = repo_root / "docs" / "data" / OBSERVE_NAME
    reg_path = repo_root / "docs" / "data" / REGISTRATION_STORE_NAME
    registration_id = REGISTRATION_ID
    if reg_path.is_file():
        reg = read_json(reg_path)
        registration_id = str(reg.get("registration_id") or registration_id)

    if not observe_path.is_file():
        return {
            "schema_version": SCHEMA_VERSION,
            "generated_at": moment.isoformat(),
            "influences_live": False,
            "observe_status": "missing",
            "registration_id": registration_id,
            "columns": {},
        }

    observe = read_json(observe_path)
    episodes = observe.get("episodes") if isinstance(observe.get("episodes"), list) else []

    columns: dict[str, Any] = {}
    for col in COMPARISON_COLUMNS:
        columns[col] = score_column(episodes, col, kind="comparison")
    for col in BENCH_COLUMNS:
        columns[col] = score_column(episodes, col, kind="bench_filter")

    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": moment.isoformat(),
        "influences_live": False,
        "observe_status": "ok",
        "observe_generated_at": observe.get("generated_at"),
        "registration_id": registration_id,
        "scoring": {
            "block_unit": "iso_entry_week_mean",
            "statistic": "challenger_minus_primary_fair_cost_fraction",
            "mixture": "normal_mixture_one_sided_evalue",
            "alpha_gentle": ALPHA_GENTLE,
            "alpha_large": ALPHA_LARGE,
        },
        "columns": columns,
    }


def refresh_strategy_book_sequential_bounds(
    *,
    repo_root: Path | None = None,
    now: datetime | None = None,
    persist: bool = True,
) -> dict[str, Any]:
    root = Path(repo_root or Path("."))
    payload = build_sequential_bounds_payload(repo_root=root, now=now)
    if persist:
        write_json(root / "docs" / "data" / STORE_NAME, payload)
    return payload


def ops_findings_from_strategy_book_sequential_bounds(
    payload: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    if not isinstance(payload, dict):
        return [
            {
                "severity": "warn",
                "category": CATEGORY,
                "title": TITLE_FAILED,
                "summary": "Sequential bounds payload was empty. Fail closed.",
                "auto_fixable": False,
            }
        ]
    if payload.get("observe_status") == "missing":
        return [
            {
                "severity": "warn",
                "category": CATEGORY,
                "title": TITLE_FAILED,
                "summary": "Strategy book observe store missing; sequential bounds not scored.",
                "auto_fixable": False,
            }
        ]

    findings: list[dict[str, Any]] = []
    columns = payload.get("columns") if isinstance(payload.get("columns"), dict) else {}
    for col, row in sorted(columns.items()):
        if not isinstance(row, dict):
            continue
        seq = row.get("sequential") if isinstance(row.get("sequential"), dict) else {}
        if seq.get("promotion_boundary_crossed"):
            findings.append(
                {
                    "severity": "info",
                    "category": CATEGORY,
                    "title": TITLE_PROMOTION,
                    "summary": (
                        f"{col} ({row.get('promotion_tier')}): promotion e-value "
                        f"{seq.get('final_promotion_e_value'):.2g} ≥ "
                        f"{seq.get('e_value_threshold'):.2g}; sequential only "
                        f"(hard_gates.met={row.get('hard_gates', {}).get('met')})."
                    ),
                    "auto_fixable": False,
                }
            )
        if seq.get("futility_boundary_crossed"):
            findings.append(
                {
                    "severity": "info",
                    "category": CATEGORY,
                    "title": TITLE_FUTILITY,
                    "summary": (
                        f"{col}: futility e-value crossed at block "
                        f"{seq.get('futility_crossed_at_block')}."
                    ),
                    "auto_fixable": False,
                }
            )

    if not any(f["title"] == TITLE_PROMOTION for f in findings) and not any(
        f["title"] == TITLE_FUTILITY for f in findings
    ):
        scored = sum(1 for row in columns.values() if isinstance(row, dict))
        findings.append(
            {
                "severity": "info",
                "category": CATEGORY,
                "title": TITLE_REFRESHED,
                "summary": (
                    f"Sequential bounds refreshed for {scored} columns; "
                    "no promotion or futility boundary crossed."
                ),
                "auto_fixable": False,
            }
        )
    return findings


def main() -> None:
    parser = argparse.ArgumentParser(description="Refresh strategy-book sequential bounds store.")
    parser.add_argument("--repo-root", type=Path, default=Path("."))
    parser.add_argument("--no-persist", action="store_true")
    args = parser.parse_args()
    payload = refresh_strategy_book_sequential_bounds(
        repo_root=args.repo_root,
        persist=not args.no_persist,
    )
    print(payload.get("generated_at"), payload.get("observe_status"))


if __name__ == "__main__":
    main()
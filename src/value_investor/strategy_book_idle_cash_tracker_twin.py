"""Idle cash market-tracker twin for owner-strategy-book-v0 (observe-only).

Same primary entries and exits as the running book; only whether idle slot cash
earns the equal-weight forward tracker differs. Cold-start epoch — no back-labelling.
"""

from __future__ import annotations

import argparse
import json
import statistics
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from value_investor.storage import read_json, write_json
from value_investor.strategy_book_cash_limited_ftl_siblings import (
    _annualise_simple,
    _build_forward_names,
    _load_forward_context,
    _parse_day,
    _time_weighted_return,
)
from value_investor.strategy_book_observe import (
    COLUMN_PRIMARY,
    capital_days_return,
)
from value_investor.strategy_book_ranking_lab import registered_order
from value_investor.strategy_book_rules import (
    OBSERVE_STORE_NAME,
    SLOT_COUNT,
    STAKE_UNITS,
)
from value_investor.strategy_book_signals import repo_paths
from value_investor.strategy_book_sizing_lab import (
    TRACKER_SWITCH_COST,
    IndexAccumulator,
    SizingRule,
)
from value_investor.strategy_book_sizing_lab import simulate as sizing_simulate

CAPITAL_EPOCH_ID = "idle-cash-tracker-twin-v0"
FREEZE_MARKER_ID = "idle-cash-tracker-twin-seal-2026-12-28"
COLD_START_DATE = date(2026, 12, 28)
REGISTRATION_ID = "twin-idle-cash-tracker-v0"

LEARNING_QUESTION = (
    "Does parking unused slot cash in a market tracker improve capital-days return "
    "without changing entries or exits?"
)

STORE_NAME = "strategy_book_idle_cash_tracker_twin.json"
REGISTRATION_PATH = "docs/data/strategy_book_idle_cash_tracker_twin_registration.json"
OPS_DOC = "docs/ops/strategy-book-idle-cash-tracker-twin.md"

TITLE_REFRESHED = "Strategy book idle-cash tracker twin refreshed"
TITLE_FAILED = "Strategy book idle-cash tracker twin failed"

OPENING_CASH_UNITS = float(SLOT_COUNT * STAKE_UNITS)


@dataclass(frozen=True)
class PortfolioVariant:
    column: str
    use_tracker: bool
    note: str


VARIANTS: tuple[PortfolioVariant, ...] = (
    PortfolioVariant("primary_cash_idle", False, "Registered 20-slot book; idle cash uninvested."),
    PortfolioVariant(
        "slots20_tracker",
        True,
        "Registered 20-slot book; idle cash in the equal-weight forward tracker (L733).",
    ),
)


def _utcnow() -> datetime:
    return datetime.now(UTC)


def store_path(repo_root: Path) -> Path:
    return Path(repo_root) / "docs" / "data" / STORE_NAME


def _sizing_rule(column: str) -> SizingRule:
    from value_investor.strategy_book_sizing_lab import SIZING_RULES

    return next(rule for rule in SIZING_RULES if rule.column == column)


def _build_tracker_returns(
    specs: list[Any],
    calendar: list[date],
) -> dict[str, float]:
    acc = IndexAccumulator(calendar)
    acc.add(specs)
    return acc.daily_returns()


def _primary_episodes(
    observe: dict[str, Any],
    *,
    cold_start: date,
    scoring_date: date,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for episode in observe.get("episodes") or []:
        if not isinstance(episode, dict):
            continue
        if episode.get("column") != COLUMN_PRIMARY:
            continue
        fill = episode.get("fill_session")
        if not fill:
            continue
        if _parse_day(str(fill)) < cold_start:
            continue
        rows.append(dict(episode))
    rows.sort(key=lambda item: (str(item.get("fill_session")), str(item.get("ticker"))))
    for episode in rows:
        exit_raw = episode.get("exit_session")
        if exit_raw:
            held = max(
                (_parse_day(str(exit_raw)) - _parse_day(str(episode["fill_session"]))).days, 1
            )
        else:
            held = max((scoring_date - _parse_day(str(episode["fill_session"]))).days, 1)
        episode.setdefault("stake", float(STAKE_UNITS))
        episode.setdefault("held_calendar_days", held)
        if episode.get("capital_return") is None and episode.get("fair_cost_return") is not None:
            episode["capital_return"] = episode["fair_cost_return"]
    return rows


def _episode_cdr_rows(episodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "stake": episode.get("stake"),
            "capital_return": episode.get("capital_return"),
            "held_calendar_days": episode.get("held_calendar_days"),
        }
        for episode in episodes
        if episode.get("capital_return") is not None
    ]


def _weekday_calendar(first: date, last: date) -> list[date]:
    days: list[date] = []
    cursor = first
    while cursor <= last:
        if cursor.weekday() < 5:
            days.append(cursor)
        cursor += timedelta(days=1)
    return days


@dataclass
class _Lot:
    market: str
    ticker: str
    stake: float
    fill_session: date
    exit_session: date
    fair_cost_return: float
    episode: dict[str, Any]


def _simulate_fixed_fills_mtm(
    *,
    episodes: list[dict[str, Any]],
    calendar: list[date],
    name_by_key: dict[str, Any],
    tracker: dict[str, float] | None,
    use_tracker: bool,
    scoring_date: date,
) -> dict[str, Any]:
    """Portfolio walk: fixed primary fills, optional tracker on cash, daily M2M."""
    lots: list[_Lot] = []
    for episode in episodes:
        fill = _parse_day(str(episode["fill_session"]))
        exit_raw = episode.get("exit_session")
        exit_session = _parse_day(str(exit_raw)) if exit_raw else scoring_date
        ret = episode.get("fair_cost_return")
        if ret is None:
            ret = episode.get("capital_return")
        if ret is None:
            continue
        lots.append(
            _Lot(
                market=str(episode.get("market") or ""),
                ticker=str(episode.get("ticker") or ""),
                stake=float(episode.get("stake") or STAKE_UNITS),
                fill_session=fill,
                exit_session=exit_session,
                fair_cost_return=float(ret),
                episode=episode,
            )
        )
    by_fill: dict[str, list[_Lot]] = defaultdict(list)
    by_exit: dict[str, list[_Lot]] = defaultdict(list)
    for lot in lots:
        by_fill[lot.fill_session.isoformat()].append(lot)
        by_exit[lot.exit_session.isoformat()].append(lot)

    switch = TRACKER_SWITCH_COST if use_tracker and tracker else 0.0
    cash = OPENING_CASH_UNITS
    open_lots: list[_Lot] = []
    nav_path: list[float] = []
    cash_share_path: list[float] = []
    taken: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    calendar_text = [day.isoformat() for day in calendar]

    for session in calendar:
        day = session.isoformat()
        if use_tracker and tracker:
            cash *= 1.0 + float(tracker.get(day, 0.0))

        still: list[_Lot] = []
        for lot in open_lots:
            if lot.exit_session == session:
                cash += lot.stake * (1.0 + lot.fair_cost_return) * (1.0 - switch)
            else:
                still.append(lot)
        open_lots = still

        for lot in by_fill.get(day, []):
            spend = min(lot.stake, cash) if cash > 0 else lot.stake
            cash -= spend
            if spend < lot.stake - 1e-9:
                skipped.append(
                    {
                        "market": lot.market,
                        "ticker": lot.ticker,
                        "fill_session": day,
                        "reason": "insufficient_cash",
                    }
                )
            open_lots.append(lot)
            taken.append(lot.episode)

        # Mark open lots via committed charts when we have a walker name.
        mtm_nav = cash
        for lot in open_lots:
            key = f"{lot.market}:{lot.ticker}"
            name = name_by_key.get(key)
            if name is None or not name.prices.has_session(session):
                mtm_nav += lot.stake
                continue
            download = name.prices.download_for(session)
            if download is None:
                mtm_nav += lot.stake
                continue
            entry_px = download.close(lot.fill_session)
            close_px = download.close(session)
            if entry_px is None or close_px is None or entry_px <= 0:
                mtm_nav += lot.stake
                continue
            from value_investor.strategy_book_observe import _fair

            mtm_nav += lot.stake * (1.0 + _fair(float(entry_px), float(close_px), lot.market))
        nav_path.append(mtm_nav)
        cash_share_path.append(cash / mtm_nav if mtm_nav > 0 else 0.0)

    span_days = max((calendar[-1] - calendar[0]).days, 1) if len(calendar) >= 2 else 1
    twr = _time_weighted_return(calendar_text, nav_path, {})
    max_dd = 0.0
    running_peak = OPENING_CASH_UNITS
    for value in nav_path:
        running_peak = max(running_peak, value)
        if running_peak > 0:
            max_dd = min(max_dd, value / running_peak - 1.0)

    closed_for_cdr = _episode_cdr_rows(taken)
    return {
        "trades_taken": len(taken),
        "trades_skipped": len(skipped),
        "skipped": skipped,
        "metrics": {
            "time_weighted_return": twr,
            "time_weighted_return_annualised": _annualise_simple(twr, span_days),
            "capital_days_return": capital_days_return(closed_for_cdr),
            "max_drawdown_mtm": max_dd,
            "mean_cash_share": statistics.fmean(cash_share_path) if cash_share_path else None,
            "mean_idle_cash_share": statistics.fmean(cash_share_path) if cash_share_path else None,
            "end_nav": nav_path[-1] if nav_path else cash,
        },
    }


def _dyn5_25_tracker_board(
    episodes: list[dict[str, Any]],
    tracker: dict[str, float] | None,
) -> dict[str, Any]:
    """Challenger sizing column — may skip other fills; not same entries as primary."""
    rule = _sizing_rule("dyn5_25_tracker")
    result = sizing_simulate(episodes, registered_order, rule, tracker)
    return {
        "note": "Sizing-lab dyn5_25_tracker on the same episode pool; skips may differ from primary.",
        "trades_taken": result.get("trades_taken"),
        "trades_skipped": result.get("trades_skipped"),
        "metrics": {
            "annualised_return": result.get("annualised_return"),
            "max_drawdown": result.get("max_drawdown"),
            "mean_cash_share": result.get("mean_cash_share"),
        },
    }


def refresh_idle_cash_tracker_twin(
    *,
    repo_root: Path,
    now: datetime | None = None,
    persist: bool = True,
) -> dict[str, Any]:
    moment = now or _utcnow()
    root = Path(repo_root)
    paths = repo_paths(root)
    observe_path = paths.data / OBSERVE_STORE_NAME
    observe = read_json(observe_path) if observe_path.is_file() else None
    if not observe:
        raise FileNotFoundError(f"{OBSERVE_STORE_NAME} required")

    scoring_date = moment.date()
    episodes = _primary_episodes(observe, cold_start=COLD_START_DATE, scoring_date=scoring_date)
    forward_ctx = _load_forward_context(paths, moment, COLD_START_DATE)
    calendar = list(forward_ctx["calendar"])
    if not calendar:
        calendar = _weekday_calendar(COLD_START_DATE, scoring_date)
    else:
        calendar = [day for day in calendar if day >= COLD_START_DATE and day <= scoring_date]
        if not calendar:
            calendar = _weekday_calendar(COLD_START_DATE, scoring_date)

    specs = forward_ctx["specs"]
    tracker = _build_tracker_returns(specs, calendar)
    _, name_by_key = _build_forward_names(specs, forward_ctx["options"])

    primary_ref = {
        "registration_id": "owner-strategy-book-v0",
        "episode_count": len(episodes),
        "metrics": {
            "capital_days_return": capital_days_return(_episode_cdr_rows(episodes)),
        },
    }

    books: dict[str, Any] = {}
    for variant in VARIANTS:
        books[variant.column] = {
            **variant.__dict__,
            **_simulate_fixed_fills_mtm(
                episodes=episodes,
                calendar=calendar,
                name_by_key=name_by_key,
                tracker=tracker,
                use_tracker=variant.use_tracker,
                scoring_date=scoring_date,
            ),
        }

    cash_metrics = books["primary_cash_idle"]["metrics"]
    tracker_metrics = books["slots20_tracker"]["metrics"]
    comparison: dict[str, Any] = {
        "slots20_tracker_minus_cash_idle": {
            "time_weighted_return": _delta(
                tracker_metrics.get("time_weighted_return"),
                cash_metrics.get("time_weighted_return"),
            ),
            "capital_days_return": _delta(
                tracker_metrics.get("capital_days_return"),
                cash_metrics.get("capital_days_return"),
            ),
            "max_drawdown_mtm": _delta(
                tracker_metrics.get("max_drawdown_mtm"),
                cash_metrics.get("max_drawdown_mtm"),
            ),
            "mean_idle_cash_share": _delta(
                tracker_metrics.get("mean_idle_cash_share"),
                cash_metrics.get("mean_idle_cash_share"),
            ),
        },
        "primary_reference_capital_days_return": primary_ref["metrics"].get("capital_days_return"),
    }

    payload: dict[str, Any] = {
        "schema_version": 1,
        "registration_id": REGISTRATION_ID,
        "capital_epoch_id": CAPITAL_EPOCH_ID,
        "freeze_marker_id": FREEZE_MARKER_ID,
        "cold_start_session": COLD_START_DATE.isoformat(),
        "learning_question": LEARNING_QUESTION,
        "influences_live": False,
        "observe_only": True,
        "demo_mirror": False,
        "parent_registration_id": "owner-strategy-book-v0",
        "difference_from_primary": (
            "Idle slot cash in the equal-weight forward tracker (fee and switch costs "
            "from the sizing lab); same primary fill and exit sessions."
        ),
        "opening_cash_units": OPENING_CASH_UNITS,
        "tracker": {
            "kind": "equal_weight_forward_universe",
            "switch_cost": TRACKER_SWITCH_COST,
            "sessions": len(tracker),
        },
        "readiness_gate": readiness_gate_spec(),
        "generated_at": moment.isoformat(),
        "scoring_date": scoring_date.isoformat(),
        "calendar_sessions": len(calendar),
        "forward_load_errors": forward_ctx.get("errors"),
        "primary_reference": primary_ref,
        "books": books,
        "challenger": _dyn5_25_tracker_board(episodes, tracker),
        "comparison": comparison,
        "ops_doc": OPS_DOC,
        "registration_path": REGISTRATION_PATH,
    }
    if persist:
        dest = store_path(root)
        dest.parent.mkdir(parents=True, exist_ok=True)
        write_json(dest, payload, compact=False)
        payload["path"] = str(dest)
    return payload


def _delta(a: Any, b: Any) -> float | None:
    if a is None or b is None:
        return None
    return float(a) - float(b)


def readiness_gate_spec() -> dict[str, Any]:
    return {
        "promotion": "none_automatic",
        "review_at": "strategy_book_version_review_2_or_later",
        "requires": [
            "48_counted_mature_episodes_on_primary_since_cold_start",
            "slots20_tracker_time_weighted_return_leads_primary_cash_idle_on_26_weekly_screens_with_bootstrap_interval_excluding_zero",
            "slots20_tracker_capital_days_return_not_below_primary_reference",
            "marked_to_market_max_drawdown_not_worse_than_primary_cash_idle_by_more_than_0.05_without_twr_lead",
            "owner_sign_off_in_version_review",
        ],
        "note": (
            "US rehearsal sizing-lab drawdowns were not like-for-like M2M; forward twin "
            "uses daily chart marks on open lots. Challenger dyn5_25_tracker is scored "
            "separately and does not share the same entry set."
        ),
    }


def _finding_summary(payload: dict[str, Any]) -> str:
    comp = payload.get("comparison", {}).get("slots20_tracker_minus_cash_idle", {})
    books = payload.get("books", {})
    cash = books.get("primary_cash_idle", {}).get("metrics", {})
    trk = books.get("slots20_tracker", {}).get("metrics", {})
    ep = payload.get("primary_reference", {}).get("episode_count")
    twr_d = comp.get("time_weighted_return")
    cdr_d = comp.get("capital_days_return")
    twr_s = f"{float(twr_d):+.4g}" if twr_d is not None else "n/a"
    cdr_s = f"{float(cdr_d):+.4g}" if cdr_d is not None else "n/a"
    return (
        f"episodes {ep} cash TWR {cash.get('time_weighted_return')} "
        f"tracker TWR {trk.get('time_weighted_return')} ΔTWR {twr_s} ΔCDR {cdr_s} "
        f"ΔM2Mdd {comp.get('max_drawdown_mtm')}. Observe-only; influences_live false."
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
        payload = refresh_idle_cash_tracker_twin(repo_root=root, now=moment, persist=persist)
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
        description="Observe-only idle-cash market tracker twin for the strategy book."
    )
    parser.add_argument("--repo-root", type=Path, default=Path())
    parser.add_argument("--no-write", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    payload = refresh_idle_cash_tracker_twin(
        repo_root=Path(args.repo_root),
        persist=not args.no_write,
    )
    if args.json:
        print(json.dumps(payload, indent=2, default=str))
    else:
        print(json.dumps({"comparison": payload.get("comparison")}, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

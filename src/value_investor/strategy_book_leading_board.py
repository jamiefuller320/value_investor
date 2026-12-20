"""Weekly leading board for the sealed strategy book (observe-only).

Aggregates early outcome proxies from committed stores: forward observe episodes,
memo Call63 boards, selection fifths, and demo fill slippage. Every metric block
carries ``leading_only: true``. Does not feed promotion, thickness, or any gate.
``influences_live`` is false.

The 10 / 21 / 63 session fair-cost and excess medians are **hold-to-horizon marks**
from the fill close on the name's chart. They do **not** use the book's actual exit
(an episode closed at session 15 still receives a 21-session mark when the chart
extends that far). Blocks carrying these medians set
``basis: "hold_to_horizon_mark_ignores_actual_exit"``.
"""

from __future__ import annotations

import argparse
import json
import statistics
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from value_investor.n200_tech_timing_observe import episode_return
from value_investor.ops_weekly_digest import iso_week_key
from value_investor.storage import read_json
from value_investor.strategy_book_demo_mirror import STORE_NAME as DEMO_LEDGER_NAME
from value_investor.strategy_book_demo_mirror import slippage_summary
from value_investor.strategy_book_memo_calls import STORE_NAME as MEMO_CALLS_STORE_NAME
from value_investor.strategy_book_memo_calls import (
    _buy_tier_tickers,
    _ChartCache,
    _close_on,
    _finite,
    _session_offset,
    matched_excess_gross,
)
from value_investor.strategy_book_observe import SELECTION_FIFTHS, _fair, _median
from value_investor.strategy_book_rules import COLUMN_PRIMARY, OBSERVE_STORE_NAME
from value_investor.strategy_book_signals import parse_day, repo_paths

STORE_NAME = "strategy_book_leading_board.json"
OPS_DOC = "docs/ops/ops-monitor.md"
SPEC_DOC = "project-store/docs/faster-learning-options.md"

HORIZONS_SESSIONS: tuple[int, ...] = (10, 21, 63)
HORIZON_MARK_BASIS = "hold_to_horizon_mark_ignores_actual_exit"
SELECTION_FEATURE = "composite_score"
REGIME_SUPPORTIVE = frozenset({"above", "sideways"})
REGIME_STRESSED = frozenset({"below"})

STALE_AFTER = timedelta(days=5)

TITLE_REFRESHED = "Strategy book leading board refreshed"
TITLE_FAILED = "Strategy book leading board failed"
TITLE_MISSING = "Strategy book leading board missing"
TITLE_STALE = "Strategy book leading board stale"
TITLE_UNREADABLE = "Strategy book leading board unreadable"

LEADING_TAG = {
    "leading_only": True,
    "not_a_gate": True,
    "influences_live": False,
}


def store_path(repo_root: Path) -> Path:
    return Path(repo_root) / "docs" / "data" / STORE_NAME


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _parse_generated_at(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _primary_filled(episodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for episode in episodes:
        if episode.get("column") != COLUMN_PRIMARY:
            continue
        if not str(episode.get("fill_session") or "").strip():
            continue
        rows.append(episode)
    return rows


def _fair_for_episode(entry_px: float, exit_px: float, episode: dict[str, Any]) -> float:
    buy = _finite(episode.get("buy_cost_pct"))
    sell = _finite(episode.get("sell_cost_pct"))
    if buy is not None and sell is not None:
        return episode_return(entry_px, exit_px, buy_cost_pct=buy, sell_cost_pct=sell)
    market = str(episode.get("market") or "")
    return _fair(entry_px, exit_px, market)


def market_proxy_excess_gross(
    *,
    charts: _ChartCache,
    market: str,
    signal_session: date,
    fill_session: date,
    horizon_session: date,
    name_ticker: str,
    paths,
    screen_cache: dict[tuple[str, date], dict[str, dict[str, Any]]],
) -> float | None:
    """Episode gross minus equal-weight whole-screen basket (market proxy index)."""
    name_chart = charts.load(name_ticker)
    if name_chart is None:
        return None
    calendar, closes = name_chart
    entry_px = _close_on(calendar, closes, fill_session)
    exit_px = _close_on(calendar, closes, horizon_session)
    if entry_px is None or exit_px is None:
        return None
    episode_gross = exit_px / entry_px - 1.0
    _buy_tier, screened = _buy_tier_tickers(
        market, signal_session, paths, screen_cache=screen_cache
    )
    grosses: list[float] = []
    for ticker in screened:
        chart = charts.load(ticker)
        if chart is None:
            continue
        cal, cls = chart
        start_px = _close_on(cal, cls, fill_session)
        end_px = _close_on(cal, cls, horizon_session)
        if start_px is None or end_px is None or start_px <= 0:
            continue
        grosses.append(end_px / start_px - 1.0)
    if not grosses:
        return None
    return episode_gross - statistics.fmean(grosses)


def _feature_number(episode: dict[str, Any], feature: str) -> float | None:
    raw = (episode.get("snapshot") or {}).get(feature)
    if raw is None:
        raw = (episode.get("channels") or {}).get(feature)
    return _finite(raw)


def _top_quintile_episodes(episodes: list[dict[str, Any]], feature: str) -> list[dict[str, Any]]:
    rows: list[tuple[float, dict[str, Any]]] = []
    for episode in episodes:
        number = _feature_number(episode, feature)
        if number is None:
            continue
        rows.append((number, episode))
    if not rows:
        return []
    rows.sort(key=lambda item: item[0])
    total = len(rows)
    top: list[dict[str, Any]] = []
    for index, (_value, episode) in enumerate(rows):
        slot = min(SELECTION_FIFTHS - 1, index * SELECTION_FIFTHS // total)
        if slot == SELECTION_FIFTHS - 1:
            top.append(episode)
    return top


def _horizon_medians(
    by_horizon: dict[int, list[float]],
) -> dict[str, Any]:
    block: dict[str, Any] = {**LEADING_TAG, "basis": HORIZON_MARK_BASIS}
    for horizon in HORIZONS_SESSIONS:
        values = by_horizon.get(horizon) or []
        block[str(horizon)] = {
            "n": len(values),
            "median": _median(values),
            "leading_only": True,
        }
    return block


def _score_episodes_at_horizons(
    episodes: list[dict[str, Any]],
    *,
    repo_root: Path,
    charts: _ChartCache,
) -> dict[str, dict[int, list[float]]]:
    """Returns fair_cost, matched_excess, market_proxy_excess lists per horizon."""
    paths = repo_paths(repo_root)
    screen_cache: dict[tuple[str, date], dict[str, dict[str, Any]]] = {}
    fair: dict[int, list[float]] = defaultdict(list)
    matched: dict[int, list[float]] = defaultdict(list)
    proxy: dict[int, list[float]] = defaultdict(list)

    for episode in episodes:
        ticker = str(episode.get("ticker") or "")
        market = str(episode.get("market") or "")
        signal = parse_day(episode.get("signal_session"))
        fill = parse_day(episode.get("fill_session"))
        if not ticker or not market or signal is None or fill is None:
            continue
        name_chart = charts.load(ticker)
        if name_chart is None:
            continue
        calendar, closes = name_chart
        entry_px = _close_on(calendar, closes, fill)
        if entry_px is None:
            continue
        for horizon in HORIZONS_SESSIONS:
            horizon_day = _session_offset(calendar, fill, horizon)
            if horizon_day is None:
                continue
            exit_px = _close_on(calendar, closes, horizon_day)
            if exit_px is None:
                continue
            fair[horizon].append(_fair_for_episode(entry_px, exit_px, episode))
            excess, _detail = matched_excess_gross(
                charts=charts,
                market=market,
                signal_session=signal,
                fill_session=fill,
                horizon_session=horizon_day,
                name_ticker=ticker,
                paths=paths,
                screen_cache=screen_cache,
            )
            if excess is not None:
                matched[horizon].append(excess)
            proxy_ex = market_proxy_excess_gross(
                charts=charts,
                market=market,
                signal_session=signal,
                fill_session=fill,
                horizon_session=horizon_day,
                name_ticker=ticker,
                paths=paths,
                screen_cache=screen_cache,
            )
            if proxy_ex is not None:
                proxy[horizon].append(proxy_ex)

    return {
        "fair_cost": dict(fair),
        "matched_excess": dict(matched),
        "market_proxy_excess": dict(proxy),
    }


def _call63_spread_sessions_20(memo_payload: dict[str, Any] | None) -> dict[str, Any]:
    block: dict[str, Any] = {**LEADING_TAG, "n_top": None, "n_bottom": None, "spread": None}
    if not isinstance(memo_payload, dict):
        block["status"] = "memo_calls_missing"
        return block
    boards = memo_payload.get("boards")
    if not isinstance(boards, dict):
        block["status"] = "boards_missing"
        return block
    call_spread = boards.get("call_spread")
    if not isinstance(call_spread, dict):
        block["status"] = "call_spread_missing"
        return block
    sessions_20 = call_spread.get("sessions_20")
    if not isinstance(sessions_20, dict):
        block["status"] = "sessions_20_missing"
        return block
    block.update(
        {
            "status": "ok",
            "spread": _finite(sessions_20.get("spread")),
            "interval": sessions_20.get("interval"),
            "n_top": sessions_20.get("n_top"),
            "n_bottom": sessions_20.get("n_bottom"),
            "leading_only": True,
        }
    )
    return block


def _launch_share_block(
    primary: list[dict[str, Any]], observe_boards: dict[str, Any]
) -> dict[str, Any]:
    launched = [episode for episode in primary if episode.get("launched")]
    n = len(primary)
    share = len(launched) / n if n else None
    stored = observe_boards.get("launch") if isinstance(observe_boards.get("launch"), dict) else {}
    return {
        "n_episodes": n,
        "n_launched": len(launched),
        "launch_share": share,
        "observe_board_launch_share_mature": stored.get("launch_share"),
        "leading_only": True,
    }


def _selection_quintile_block(
    primary: list[dict[str, Any]],
    top_quintile: list[dict[str, Any]],
    top_scored: dict[str, dict[int, list[float]]],
) -> dict[str, Any]:
    n_with_feature = sum(
        1 for episode in primary if _feature_number(episode, SELECTION_FEATURE) is not None
    )
    if n_with_feature == 0:
        status = "feature_missing_on_episodes"
    elif not top_quintile:
        status = "insufficient_names_for_top_quintile"
    else:
        status = "ok"
    return {
        "feature": SELECTION_FEATURE,
        "fifth": SELECTION_FIFTHS,
        "status": status,
        "n_primary_with_fill": len(primary),
        "n_with_feature": n_with_feature,
        "n_in_quintile": len(top_quintile),
        "matched_excess_median": _horizon_medians(top_scored["matched_excess"]),
        "fair_cost_median_pct": _horizon_medians(top_scored["fair_cost"]),
        "leading_only": True,
    }


def _demo_slippage_block(repo_root: Path) -> dict[str, Any]:
    path = Path(repo_root) / "docs" / "data" / DEMO_LEDGER_NAME
    if not path.is_file():
        return {
            "status": "ledger_missing",
            "leading_only": True,
            **LEADING_TAG,
        }
    try:
        ledger = read_json(path)
    except (OSError, ValueError, TypeError) as exc:
        return {"status": f"unreadable: {exc}", "leading_only": True, **LEADING_TAG}
    if not isinstance(ledger, dict):
        return {"status": "invalid_ledger", "leading_only": True, **LEADING_TAG}
    slip = slippage_summary(list(ledger.get("fills") or []))
    return {
        "status": "ok",
        "measured_count": slip.get("measured_count"),
        "median_slippage_pct": slip.get("median_pct"),
        "mean_slippage_pct": slip.get("mean_pct"),
        "leading_only": True,
        **LEADING_TAG,
    }


def build_leading_board(
    repo_root: Path,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    root = Path(repo_root)
    moment = now or _utcnow()
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    data = root / "docs" / "data"
    charts_dir = data / "charts"

    observe = read_json(data / OBSERVE_STORE_NAME) if (data / OBSERVE_STORE_NAME).is_file() else {}
    if not isinstance(observe, dict):
        observe = {}
    episodes = list(observe.get("episodes") or [])
    observe_boards = observe.get("boards") if isinstance(observe.get("boards"), dict) else {}
    primary = _primary_filled(episodes)

    charts = _ChartCache(charts_dir)
    scored = _score_episodes_at_horizons(primary, repo_root=root, charts=charts)

    regime_out: dict[str, Any] = {"leading_only": True}
    for bucket in ("supportive", "stressed"):
        allowed = REGIME_SUPPORTIVE if bucket == "supportive" else REGIME_STRESSED
        subset = [ep for ep in primary if str(ep.get("regime") or "") in allowed]
        sub_scored = _score_episodes_at_horizons(subset, repo_root=root, charts=charts)
        regime_out[bucket] = {
            "n_episodes": len(subset),
            "fair_cost_median_pct": _horizon_medians(sub_scored["fair_cost"]),
            "matched_excess_median": _horizon_medians(sub_scored["matched_excess"]),
            "market_proxy_excess_median": _horizon_medians(sub_scored["market_proxy_excess"]),
            "leading_only": True,
        }

    top_quintile = _top_quintile_episodes(primary, SELECTION_FEATURE)
    top_scored = _score_episodes_at_horizons(top_quintile, repo_root=root, charts=charts)

    memo_path = data / MEMO_CALLS_STORE_NAME
    memo_payload = read_json(memo_path) if memo_path.is_file() else None
    if not isinstance(memo_payload, dict):
        memo_payload = None

    board: dict[str, Any] = {
        "schema_version": 1,
        "instrument": "strategy-book-leading-board-v0",
        "leading_only": True,
        "influences_live": False,
        "not_a_gate": True,
        "generated_at": moment.isoformat(),
        "iso_week": iso_week_key(moment),
        "horizons_sessions": list(HORIZONS_SESSIONS),
        "horizon_mark_basis": HORIZON_MARK_BASIS,
        "regime_policy": {
            "supportive": sorted(REGIME_SUPPORTIVE),
            "stressed": sorted(REGIME_STRESSED),
            "stressed_metric": "median_market_proxy_excess",
            "supportive_metric": "median_fair_cost_pct",
            "leading_only": True,
        },
        "sources": {
            "strategy_book_observe": f"docs/data/{OBSERVE_STORE_NAME}",
            "strategy_book_memo_calls": f"docs/data/{MEMO_CALLS_STORE_NAME}",
            "strategy_book_demo_ledger": f"docs/data/{DEMO_LEDGER_NAME}",
            "leading_only": True,
        },
        "counts": {
            "primary_with_fill": len(primary),
            "leading_only": True,
        },
        "overall": {
            "fair_cost_median_pct": _horizon_medians(scored["fair_cost"]),
            "matched_excess_median": _horizon_medians(scored["matched_excess"]),
            "market_proxy_excess_median": _horizon_medians(scored["market_proxy_excess"]),
            "leading_only": True,
        },
        "regime": regime_out,
        "call63_spread_sessions_20": _call63_spread_sessions_20(memo_payload),
        "launch_share": _launch_share_block(primary, observe_boards),
        "demo_fill_slippage": _demo_slippage_block(root),
        "selection_top_quintile": _selection_quintile_block(primary, top_quintile, top_scored),
        "ops_doc": OPS_DOC,
        "spec_doc": SPEC_DOC,
    }
    return board


def write_leading_board(repo_root: Path, board: dict[str, Any]) -> Path:
    path = store_path(repo_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(board, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)
    return path


def refresh_leading_board(
    *,
    repo_root: Path | None = None,
    now: datetime | None = None,
    persist: bool = True,
) -> dict[str, Any]:
    root = Path(repo_root) if repo_root is not None else Path()
    board = build_leading_board(root, now=now)
    if persist:
        dest = write_leading_board(root, board)
        board["path"] = str(dest)
    return board


def _finding_summary_from_board(board: dict[str, Any]) -> str:
    overall = board.get("overall") if isinstance(board.get("overall"), dict) else {}
    fair = (
        overall.get("fair_cost_median_pct")
        if isinstance(overall.get("fair_cost_median_pct"), dict)
        else {}
    )
    matched = (
        overall.get("matched_excess_median")
        if isinstance(overall.get("matched_excess_median"), dict)
        else {}
    )
    h63_fair = fair.get("63") if isinstance(fair.get("63"), dict) else {}
    h63_match = matched.get("63") if isinstance(matched.get("63"), dict) else {}
    call20 = board.get("call63_spread_sessions_20")
    call_spread = (
        _finite(call20.get("spread"))
        if isinstance(call20, dict) and call20.get("status") == "ok"
        else None
    )
    launch = board.get("launch_share") if isinstance(board.get("launch_share"), dict) else {}
    slip = (
        board.get("demo_fill_slippage") if isinstance(board.get("demo_fill_slippage"), dict) else {}
    )
    top = (
        board.get("selection_top_quintile")
        if isinstance(board.get("selection_top_quintile"), dict)
        else {}
    )

    top_match = (
        top.get("matched_excess_median")
        if isinstance(top.get("matched_excess_median"), dict)
        else {}
    )
    h63_top = top_match.get("63") if isinstance(top_match.get("63"), dict) else {}
    counts = board.get("counts") if isinstance(board.get("counts"), dict) else {}
    return (
        f"primary n={counts.get('primary_with_fill')} "
        f"fair_cost@63 n={h63_fair.get('n')} median={h63_fair.get('median')} "
        f"matched@63 n={h63_match.get('n')} median={h63_match.get('median')} "
        f"Call63 spread@20={call_spread} "
        f"launch_share={launch.get('launch_share')} "
        f"demo_slippage_median_pct={slip.get('median_slippage_pct')} "
        f"top_quintile_matched@63 n={h63_top.get('n')}. "
        "Leading-only observe; not a promotion gate."
    )


def findings_for_store(
    repo_root: Path,
    *,
    now: datetime | None = None,
    persist: bool = True,
) -> list[dict[str, Any]]:
    moment = now or _utcnow()
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    root = Path(repo_root)
    try:
        board = refresh_leading_board(repo_root=root, now=moment, persist=persist)
    except (OSError, ValueError, TypeError, KeyError) as exc:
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
            "summary": _finding_summary_from_board(board),
            "auto_fixable": False,
        }
    ]


def leading_board_read_findings(
    repo_root: Path,
    *,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Read the committed store without recomputing."""
    moment = now or _utcnow()
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    path = store_path(repo_root)
    if not path.is_file():
        return [
            {
                "severity": "warn",
                "category": "research",
                "title": TITLE_MISSING,
                "summary": f"{path.as_posix()} is missing.",
                "auto_fixable": False,
            }
        ]
    try:
        payload = read_json(path)
    except (OSError, ValueError, TypeError) as exc:
        return [
            {
                "severity": "warn",
                "category": "research",
                "title": TITLE_UNREADABLE,
                "summary": str(exc),
                "auto_fixable": False,
            }
        ]
    if not isinstance(payload, dict) or not payload.get("leading_only"):
        return [
            {
                "severity": "warn",
                "category": "research",
                "title": TITLE_UNREADABLE,
                "summary": "Store is missing leading_only marker.",
                "auto_fixable": False,
            }
        ]
    generated = _parse_generated_at(payload.get("generated_at"))
    if generated is None or moment - generated > STALE_AFTER:
        age = "missing generated_at" if generated is None else generated.date().isoformat()
        return [
            {
                "severity": "warn",
                "category": "research",
                "title": TITLE_STALE,
                "summary": (
                    f"generated_at is {age}; stale if older than {STALE_AFTER.days} calendar days."
                ),
                "auto_fixable": False,
            }
        ]
    return [
        {
            "severity": "info",
            "category": "research",
            "title": TITLE_REFRESHED,
            "summary": _finding_summary_from_board(payload),
            "auto_fixable": False,
        }
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Weekly strategy-book leading board (observe-only)."
    )
    parser.add_argument("--repo-root", type=Path, default=Path())
    parser.add_argument("--no-write", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    board = refresh_leading_board(repo_root=args.repo_root, persist=not args.no_write)
    if args.json:
        print(json.dumps(board, indent=2, default=str))
    else:
        print(
            json.dumps({"counts": board.get("counts"), "iso_week": board.get("iso_week")}, indent=2)
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

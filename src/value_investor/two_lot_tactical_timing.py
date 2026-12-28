"""Tactical-lot timing overlays on the two-lot replay (L569, observe-only).

Learning question is in ``LEARNING_QUESTION`` and docs/ops/two-lot-tactical-timing.md.

Re-scores existing overlay *ideas* on the tactical fraction of ``core_kept`` only:
pass-price baseline, timing-wait deferral, trade-plan dip limit when logged, DCA
spread entry, hold high-water envelope, and post-exit shadow peaks. Core lots are
unchanged; this module never edits books or fills.

Fixed-stake v0 (100 units); primary scoreboard unit is fair-cost episode %.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, timedelta
from pathlib import Path
from statistics import median
from typing import Any

from value_investor.core_sell_trigger import core_sell_reason, note_thesis_streak
from value_investor.cue_consumer_mft_walker import fixed_stake_pnl
from value_investor.entry_dca_overlay import DEFAULT_CADENCES, score_cadence
from value_investor.two_lot_replay import (
    STOP_BELOW_FILL,
    TARGET_ABOVE_FILL,
    TRACK_ID,
    _apply_sells,
    _avg_fill,
    _blank_position,
    _buy,
    _candidate_rows,
    _costs_and_knobs,
    _desired_budget,
    _drop_flat,
    _entry_day,
    _lazy_external,
    _load_acted,
    _nav,
    _optional_float,
    _plan_level,
    _price_map,
    _round,
    _shares,
    _targets,
)

LEARNING_QUESTION = (
    "On the wide buy-tier two-lot replay, does scoring entry and exit timing "
    "overlays on the tactical sleeve only (dip limit, timing wait, DCA spread, "
    "hold high-water and post-exit shadow) explain or beat pass-price tactical "
    "episodes on fair-cost episode % — without delaying core buys or selling the "
    "core lot?"
)
FINDING_TITLE = "Tactical timing overlay beats replay baseline on two-lot sleeve"
MIN_TRIGGER_PASSES = 60
MIN_CLOSED_EPISODES = 5
FIXED_STAKE_UNITS = 100.0
EDGE_MIN = 0.01
EXIT_SHADOW_DAYS = 28

ENTRY_OVERLAYS = ("replay_baseline", "timing_wait", "dip_limit", "dca_2x_weekly")


def _plan_tactical_limit(row: dict[str, Any] | None) -> float | None:
    if not row:
        return None
    plan = row.get("trade_plan") or {}
    if not isinstance(plan, dict):
        return None
    for key in ("tactical_limit", "core_limit"):
        level = _optional_float(plan.get(key))
        if level is not None and level > 0:
            return level
    return None


def _tactical_exit_reason(
    *,
    price: float,
    row: dict[str, Any] | None,
    pos: dict[str, Any],
    rank_exit: bool,
) -> str | None:
    tactical = float(pos["shares_tactical"])
    if tactical <= 0:
        return None
    fill = _avg_fill(pos, "tactical") or price
    target = _plan_level(row, "tactical_take_profit") or fill * TARGET_ABOVE_FILL
    stop = _plan_level(row, "tactical_stop_loss") or fill * STOP_BELOW_FILL
    if price >= target or price <= stop or rank_exit:
        if price >= target:
            return "target"
        if price <= stop:
            return "stop"
        return "rank"
    return None


def _close_episode(
    episode: dict[str, Any],
    *,
    exit_price: float,
    exit_reason: str,
    closed_at: str,
    pass_index: int,
) -> None:
    episode["status"] = "closed"
    episode["exit_price"] = round(float(exit_price), 4)
    episode["exit_reason"] = exit_reason
    episode["closed_at"] = closed_at
    episode["pass_index_close"] = pass_index
    prices = [float(m["price"]) for m in episode.get("marks") or [] if m.get("price")]
    entry = float(episode["entry_price"])
    if prices and entry > 0:
        peak = max(prices)
        episode["peak_during_hold_pct"] = _round(peak / entry - 1.0)
        episode["hwm_forfeit_pct"] = _round(
            (peak - float(exit_price)) / float(exit_price) if exit_price > 0 else 0.0
        )
    else:
        episode["peak_during_hold_pct"] = None
        episode["hwm_forfeit_pct"] = None


def extract_tactical_episodes(
    passes: list[dict[str, Any]],
    *,
    buy_cost: float,
    sell_cost: float,
    exit_confirm: int = 2,
    reentry_cooldown: int = 1,
    min_notional: float = 10.0,
    max_positions: int = 120,
    starting_cash: float = 1000.0,
    external_price: Callable[[str, date], float | None] | None = None,
) -> list[dict[str, Any]]:
    """Walk ``core_kept`` and record fixed-stake tactical open/close episodes."""
    policy = "core_kept"
    book: dict[str, Any] = {
        "cash": float(starting_cash),
        "costs": 0.0,
        "buys": 0,
        "sells": 0,
        "rank_exits": 0,
        "target_sales": 0,
        "stop_sales": 0,
        "skims": 0,
        "residual_donations": 0,
        "core_thesis_exits": 0,
        "screen_avoid_exits": 0,
        "research_failed_exits": 0,
        "external_fills": 0,
        "positions": {},
        "cooldown": {},
        "reentry_cooldown": int(reentry_cooldown),
    }
    streaks: dict[str, int] = {}
    thesis_streaks: dict[str, int] = {}
    last_price: dict[str, float] = {}
    open_episodes: dict[str, dict[str, Any]] = {}
    closed: list[dict[str, Any]] = []

    for pass_index, entry in enumerate(passes):
        prices = _price_map(entry, {})
        day = _entry_day(entry)
        if external_price is not None and day is not None:
            for ticker in list(book["positions"]):
                if ticker in prices:
                    continue
                filled = external_price(ticker, day)
                if filled is not None and filled > 0:
                    prices[ticker] = float(filled)
                    book["external_fills"] += 1
        for ticker, prev in last_price.items():
            prices.setdefault(ticker, prev)
        last_price = prices
        target_rows = _targets(entry)[: int(max_positions)]
        targets = {str(row["ticker"]): row for row in target_rows}
        logged_rows = _candidate_rows(entry)
        held = list(book["positions"])
        reentered: set[str] = set()
        for ticker in set(held) | set(targets):
            if ticker in targets:
                if streaks.get(ticker, 0) > 0:
                    reentered.add(ticker)
                streaks[ticker] = 0
            elif ticker in book["positions"]:
                streaks[ticker] = streaks.get(ticker, 0) + 1
        for ticker in held:
            note_thesis_streak(thesis_streaks, ticker, logged_rows.get(ticker))
        for ticker in reentered:
            pos = book["positions"].get(ticker)
            if pos is not None:
                pos["reopen_below"] = None

        logged_at = str(entry.get("logged_at") or "")
        tactical_before_pass = {
            ticker: float(pos["shares_tactical"]) for ticker, pos in book["positions"].items()
        }

        _apply_sells(
            book,
            policy,
            targets,
            prices,
            streaks,
            thesis_streaks,
            logged_rows,
            exit_confirm=int(exit_confirm),
            sell_cost=float(sell_cost),
        )

        for ticker, before in tactical_before_pass.items():
            pos = book["positions"].get(ticker)
            after = float(pos["shares_tactical"]) if pos else 0.0
            if before > 1e-9 and after <= 1e-9 and ticker in open_episodes:
                price = prices.get(ticker)
                if price is None:
                    continue
                row = targets.get(ticker)
                streak = 0 if row is not None else streaks.get(ticker, 0)
                rank_exit = streak >= exit_confirm
                pos_snapshot = {
                    **_blank_position(),
                    "shares_tactical": before,
                    "fill_tactical": before * float(open_episodes[ticker]["entry_price"]),
                }
                reason = (
                    _tactical_exit_reason(
                        price=float(price),
                        row=row,
                        pos=pos_snapshot,
                        rank_exit=rank_exit,
                    )
                    or "rank"
                )
                _close_episode(
                    open_episodes[ticker],
                    exit_price=float(price),
                    exit_reason=reason,
                    closed_at=logged_at,
                    pass_index=pass_index,
                )
                closed.append(open_episodes.pop(ticker))
        _drop_flat(book)
        nav = _nav(book, prices)
        slot = nav / len(targets) if targets else 0.0
        shortfalls: list[tuple[float, str, float, float, bool]] = []
        for ticker in targets:
            price = prices.get(ticker)
            if price is None:
                continue
            pos = book["positions"].get(ticker)
            if (
                pos is not None
                and pos.get("reopen_below") is not None
                and price <= float(pos["reopen_below"])
            ):
                pos["reopen_below"] = None
            if int(book["cooldown"].get(ticker) or 0) > 0:
                continue
            core_budget, tactical_budget = _desired_budget(
                policy,
                pos,
                slot=slot,
                price=price,
                in_cooldown=False,
                thesis_blocked=core_sell_reason(logged_rows.get(ticker)) is not None,
            )
            need = core_budget + tactical_budget
            is_new = pos is None or _shares(pos) <= 1e-12
            if need < min_notional and not is_new:
                continue
            if need > 1e-6:
                shortfalls.append((need, ticker, core_budget, tactical_budget, is_new))

        tactical_before = {
            ticker: float(book["positions"].get(ticker, _blank_position())["shares_tactical"])
            for _, ticker, _, _, _ in shortfalls
        }
        for _need, ticker, core_budget, tactical_budget, _is_new in sorted(
            shortfalls, key=lambda item: (-item[0], item[1])
        ):
            price = prices[ticker]
            if core_budget > 0:
                _buy(book, ticker, "core", core_budget, price, buy_cost)
            if tactical_budget > 0:
                _buy(book, ticker, "tactical", tactical_budget, price, buy_cost)

        for ticker, before in tactical_before.items():
            pos = book["positions"].get(ticker)
            after = float(pos["shares_tactical"]) if pos else 0.0
            if before <= 1e-9 and after > 1e-9 and ticker not in open_episodes:
                fill = _avg_fill(pos, "tactical") or prices.get(ticker) or 0.0
                row = targets.get(ticker) or logged_rows.get(ticker) or {}
                open_episodes[ticker] = {
                    "id": f"{ticker}:{logged_at}",
                    "ticker": ticker,
                    "pass_index_open": pass_index,
                    "opened_at": logged_at,
                    "started_at": logged_at,
                    "status": "open",
                    "entry_price": round(float(fill), 4),
                    "buy_cost_pct": float(buy_cost),
                    "sell_cost_pct": float(sell_cost),
                    "notional": round(FIXED_STAKE_UNITS, 2),
                    "timing_signal_at_open": str(row.get("timing_signal") or ""),
                    "dip_limit_at_open": _plan_tactical_limit(row),
                    "marks": [{"as_of": logged_at, "price": round(float(prices[ticker]), 4)}],
                }

        for ticker, episode in open_episodes.items():
            price = prices.get(ticker)
            if price is None:
                continue
            marks = episode["marks"]
            if not marks or str(marks[-1].get("as_of")) != logged_at:
                marks.append({"as_of": logged_at, "price": round(float(price), 4)})

        for ticker in list(book["cooldown"]):
            book["cooldown"][ticker] = int(book["cooldown"][ticker]) - 1
            if book["cooldown"][ticker] <= 0:
                book["cooldown"].pop(ticker, None)

    return closed


def _overlay_entry_price(
    episode: dict[str, Any], overlay_id: str
) -> tuple[float | None, str | None]:
    baseline = float(episode["entry_price"])
    marks = list(episode.get("marks") or [])
    if overlay_id == "replay_baseline":
        return baseline, None
    if overlay_id == "timing_wait":
        if str(episode.get("timing_signal_at_open") or "").lower() != "wait":
            return baseline, None
        for mark in marks[1:]:
            return float(mark["price"]), "deferred_timing_wait"
        return baseline, "no_later_mark"
    if overlay_id == "dip_limit":
        limit = episode.get("dip_limit_at_open")
        if limit is None:
            return None, "no_logged_dip_limit"
        for mark in marks:
            price = float(mark["price"])
            if price <= float(limit):
                return price, None
        return None, "dip_not_touched"
    if overlay_id == "dca_2x_weekly":
        cadence = next(c for c in DEFAULT_CADENCES if c.id == "dca_2x_weekly")
        dca_episode = {**episode, "started_at": episode.get("opened_at")}
        scored = score_cadence(dca_episode, cadence)
        if not scored.get("scored"):
            return baseline, str(scored.get("reason") or "dca_unscored")
        eff = scored.get("avg_fill")
        if eff is None:
            return baseline, "dca_fallback"
        return float(eff), None
    return baseline, "unknown_overlay"


def _attach_exit_shadow(
    episode: dict[str, Any],
    passes: list[dict[str, Any]],
    *,
    external_price: Callable[[str, date], float | None] | None,
) -> None:
    close_idx = int(episode.get("pass_index_close") or 0)
    exit_px = float(episode["exit_price"])
    ticker = str(episode["ticker"])
    close_day = _entry_day(passes[close_idx]) if close_idx < len(passes) else None
    peaks: list[float] = []
    for entry in passes[close_idx + 1 :]:
        day = _entry_day(entry)
        if close_day is not None and day is not None and (day - close_day).days > EXIT_SHADOW_DAYS:
            break
        prices = _price_map(entry, {})
        price = prices.get(ticker)
        if price is None and external_price is not None and day is not None:
            price = external_price(ticker, day)
        if price is not None and exit_px > 0:
            peaks.append(float(price) / exit_px - 1.0)
    episode["exit_shadow_peak_pct"] = _round(max(peaks)) if peaks else None


def score_episode_overlays(
    episode: dict[str, Any],
    passes: list[dict[str, Any]],
    *,
    external_price: Callable[[str, date], float | None] | None,
) -> dict[str, Any]:
    exit_px = float(episode["exit_price"])
    sell_cost = float(episode.get("sell_cost_pct") or 0.0)
    overlays: dict[str, Any] = {}
    for overlay_id in ENTRY_OVERLAYS:
        entry_px, note = _overlay_entry_price(episode, overlay_id)
        if entry_px is None:
            overlays[overlay_id] = {"scored": False, "reason": note}
            continue
        pnl = fixed_stake_pnl(
            entry_px,
            exit_px,
            stake_units=FIXED_STAKE_UNITS,
            buy_cost_pct=float(episode.get("buy_cost_pct") or 0.0),
            sell_cost_pct=sell_cost,
        )
        overlays[overlay_id] = {
            "scored": True,
            "entry_price": round(entry_px, 4),
            "fair_cost_episode_pct": _round(pnl["return_pct"]),
            "note": note,
        }
    _attach_exit_shadow(episode, passes, external_price=external_price)
    episode["overlays"] = overlays
    baseline = overlays.get("replay_baseline") or {}
    episode["baseline_fair_cost_episode_pct"] = baseline.get("fair_cost_episode_pct")
    return episode


def _median_overlay(closed: list[dict[str, Any]], overlay_id: str) -> float | None:
    values = [
        float((ep.get("overlays") or {}).get(overlay_id, {}).get("fair_cost_episode_pct"))
        for ep in closed
        if (ep.get("overlays") or {}).get(overlay_id, {}).get("scored")
    ]
    if not values:
        return None
    return _round(median(values))


def build_tactical_timing_block(
    paper_root: Path,
    *,
    track_id: str = TRACK_ID,
    passes_count: int,
    replay_status: str,
    history_fetcher: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    block: dict[str, Any] = {
        "learning_question": LEARNING_QUESTION,
        "observe_only": True,
        "influences_live": False,
        "sizing_mode": "fixed_stake",
        "fixed_stake_units": FIXED_STAKE_UNITS,
        "scoreboard_unit": "fair_cost_episode_pct",
        "status": "gated",
        "min_trigger_passes": MIN_TRIGGER_PASSES,
        "policy": "core_kept_tactical_only",
        "entry_overlays": list(ENTRY_OVERLAYS),
    }
    if passes_count < MIN_TRIGGER_PASSES:
        block["reason"] = f"fewer than {MIN_TRIGGER_PASSES} two-lot passes (L569 gate)"
        return block
    if replay_status not in {"ok", "unreliable"}:
        block["reason"] = f"two-lot replay status is {replay_status}"
        return block

    root = Path(paper_root)
    track_dir = root / track_id
    acted = _load_acted(track_dir)
    knobs = _costs_and_knobs(track_dir, acted)
    common: dict[str, Any] = {
        "buy_cost": knobs["buy_cost"],
        "sell_cost": knobs["sell_cost"],
        "exit_confirm": knobs["exit_confirm"],
        "reentry_cooldown": knobs["reentry_cooldown"],
        "min_notional": knobs["min_notional"],
        "max_positions": knobs["max_positions"],
        "starting_cash": knobs["starting_cash"],
    }
    external_price = None
    if history_fetcher is not None:
        start_day = _entry_day(acted[0])
        end_day = _entry_day(acted[-1])
        if start_day is not None and end_day is not None:
            external_price = _lazy_external(
                history_fetcher, start_day, end_day + timedelta(days=EXIT_SHADOW_DAYS)
            )
            common["external_price"] = external_price

    closed = extract_tactical_episodes(acted, **common)
    for ep in closed:
        score_episode_overlays(ep, acted, external_price=external_price)

    block["closed_episodes"] = len(closed)
    if len(closed) < MIN_CLOSED_EPISODES:
        block["status"] = "thin"
        block["reason"] = f"fewer than {MIN_CLOSED_EPISODES} closed tactical episodes"
        block["episodes_sample"] = closed[:3]
        return block

    medians = {oid: _median_overlay(closed, oid) for oid in ENTRY_OVERLAYS}
    baseline_med = medians.get("replay_baseline")
    best_id = None
    best_delta = None
    for oid in ENTRY_OVERLAYS:
        if oid == "replay_baseline" or medians.get(oid) is None or baseline_med is None:
            continue
        delta = float(medians[oid]) - float(baseline_med)
        if best_delta is None or delta > best_delta:
            best_delta = delta
            best_id = oid

    shadow_vals = [
        ep.get("exit_shadow_peak_pct")
        for ep in closed
        if ep.get("exit_shadow_peak_pct") is not None
    ]
    hwm_vals = [ep.get("hwm_forfeit_pct") for ep in closed if ep.get("hwm_forfeit_pct") is not None]

    block.update(
        {
            "status": "ok",
            "median_fair_cost_episode_pct": medians,
            "best_overlay_vs_baseline": {
                "overlay": best_id,
                "median_delta_pp": _round(best_delta) if best_delta is not None else None,
            },
            "companions": {
                "median_exit_shadow_peak_pct": _round(median(shadow_vals)) if shadow_vals else None,
                "median_hwm_forfeit_pct": _round(median(hwm_vals)) if hwm_vals else None,
            },
            "dip_limit_coverage": _round(
                sum(1 for ep in closed if ep.get("dip_limit_at_open") is not None) / len(closed)
            ),
            "limitations": (
                "Tactical sleeve only on core_kept replay; core buys/sells unchanged. "
                "Dip limit uses logged trade_plan limits only (often absent on buy_tier_level). "
                "Exit-shadow uses pass marks for up to 28 days after tactical sale."
            ),
        }
    )
    return block


def ops_finding_from_tactical_timing(payload: dict[str, Any]) -> dict[str, Any] | None:
    timing = payload.get("tactical_timing") or {}
    if timing.get("status") != "ok":
        return None
    best = timing.get("best_overlay_vs_baseline") or {}
    delta = best.get("median_delta_pp")
    overlay = best.get("overlay")
    if delta is None or overlay is None or float(delta) < EDGE_MIN:
        return None
    medians = timing.get("median_fair_cost_episode_pct") or {}
    return {
        "severity": "warn",
        "category": "paper",
        "title": FINDING_TITLE,
        "summary": (
            f"{payload.get('track_id')}: overlay {overlay} median fair-cost episode "
            f"% beats replay baseline by {float(delta):+.1%} on "
            f"{timing.get('closed_episodes')} tactical episodes "
            f"(baseline {medians.get('replay_baseline')}, {overlay} {medians.get(overlay)}). "
            "Observe-only; core lot untouched. See docs/ops/two-lot-tactical-timing.md."
        ),
        "auto_fixable": False,
    }


def attach_tactical_timing(
    payload: dict[str, Any],
    paper_root: Path,
    *,
    history_fetcher: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Merge L569 tactical-timing block into an existing two-lot replay payload."""
    block = build_tactical_timing_block(
        paper_root,
        track_id=str(payload.get("track_id") or TRACK_ID),
        passes_count=int(payload.get("passes") or 0),
        replay_status=str(payload.get("status") or "missing"),
        history_fetcher=history_fetcher,
    )
    payload["tactical_timing"] = block
    return payload

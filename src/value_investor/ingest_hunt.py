"""Hunt one name, hand the artifacts back for a commit, then hunt again.

The FTSE ingest loop already flushes a partial summary when its own runtime
budget ends, so the workflow can commit. The library sprint and maintenance jobs commit in time/size batches via
``scripts/ingest_hunt_commit.sh`` (default 10 names or 600 seconds), plus at
the slot deadline and at the end. A GitHub job timeout can drop at most one batch.
These slices keep the same name ceilings (24 on a spare stream) and the
predecessor wait (2400s). The clocks are 4200s on a spare stream and 7200s
for a maintenance slot. Each slice returns after one name so the workflow can
commit what was saved. A run stops early when the backlog is empty or the last
``INGEST_EARLY_STOP_IDLE_STREAK`` (default 3) consecutive names add no bodies.

Maintenance order is holdings, then strategy-book opens that still need a
filing body, then the rotating sample. A name that already has its bodies is
counted as visited and is not downloaded again. Rememo is not part of this
module.

After the seated books are idle, the same slice works Trading 212 catalogue
names already screened buy or strong_buy toward filing parity, resuming from
that slot's own cursor rather than the alphabetical top. Sprint and
maintenance do not write each other's cursor. ``explore`` is set only when
that buy tier is also idle. The stream-1 screen still runs after this hunt
on the same cron; a deepen does not skip it, and this module does not add a
morning workflow. Hitting the clock or the 24-name ceiling leaves both for a
later slot. While the head still needs the fat slot, an empty scheduler list
claims that head with the head loop before any catalogue name. The buy tier
does not open a book.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from value_investor.library_ingest_cascade import (
    DEFAULT_SPARE_WAIT_SECONDS,
    load_cascade_config,
    scale_spare_budget,
)
from value_investor.library_ingest_dispatch import FTSE_MAINTENANCE_MAX_RUNTIME_SECONDS
from value_investor.library_ingest_scheduler import (
    FULL_STREAM_RUNTIME,
    FULL_STREAM_TARGETS,
    MOVE_ON_LIST_DONE,
    MOVE_ON_NOTHING_IMPROVES,
    book_move_on,
    improved_count,
    load_buy_tier_cursor,
    load_rotation_cursor,
    next_open_name,
    plan_slot_rotation,
    record_buy_tier_cursor,
    record_rotation_completed,
    resume_name_order,
    seated_book_ids,
    seated_walk_continues_to_buy_tier,
    walk_catalogue_buy_tier,
    walk_slot_books,
)

logger = logging.getLogger(__name__)

MIN_SLICE_SECONDS = 45.0
EXPLORE_SKIP_CODES = frozenset({"no_gaps", "empty_strand"})
SPRINT_TARGET_CEILING = FULL_STREAM_TARGETS
SPRINT_RUNTIME_CEILING_SECONDS = FULL_STREAM_RUNTIME
MAINTENANCE_SLOT_SECONDS = FTSE_MAINTENANCE_MAX_RUNTIME_SECONDS
SPARE_WAIT_SECONDS = DEFAULT_SPARE_WAIT_SECONDS

NeedsFetch = Callable[[dict[str, Any]], bool]
Runner = Callable[[dict[str, Any], set[str]], dict[str, Any]]


def spare_budget_when_head_released(
    unfilled: int,
    *,
    stream: int = 2,
    requested_targets: int = SPRINT_TARGET_CEILING,
    requested_runtime: float = SPRINT_RUNTIME_CEILING_SECONDS,
) -> tuple[int, float, str]:
    """Width for a spare stream once the head has released the fat slot.

    The requested ceiling is the cap. A released head does not raise it, and
    it does not cut the spare to a fraction of the ceiling.
    """
    targets, runtime, mode = scale_spare_budget(
        stream,
        requested_targets,
        requested_runtime,
        config=load_cascade_config({}),
        head_needs_fat=False,
        unfilled=unfilled,
    )
    return targets, runtime, mode


def filing_coverage_needs_fetch(coverage: dict[str, Any] | None) -> bool:
    """True when the filing index is missing, empty, or still has a body gap."""
    row = coverage or {}
    total = int(row.get("filings_total") or 0)
    bodies = int(row.get("filings_with_body") or 0)
    indexed_without_body = row.get("indexed_without_body")
    if indexed_without_body is None:
        indexed_without_body = max(total - bodies, 0)
    return total == 0 or bodies == 0 or int(indexed_without_body) > 0


def market_for_holding(ticker: str, strategy_market: str | None = None) -> str:
    if strategy_market:
        return strategy_market
    upper = str(ticker or "").strip().upper()
    if upper.endswith(".L"):
        return "ftse350"
    if upper.endswith(".AX"):
        return "asx200"
    if upper.endswith(".DE"):
        return "dax"
    if upper and "." not in upper:
        return "sp500"
    return ""


def _open_episode(episode: dict[str, Any]) -> bool:
    if str(episode.get("status") or "") != "open":
        return False
    if episode.get("exit_session"):
        return False
    return bool(episode.get("fill_session"))


def build_priority_names(
    *,
    holdings: list[str] | set[str],
    episodes: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Filled strategy-book opens first (P1 rank 1), then feeder paper holdings."""
    strategy_market: dict[str, str] = {}
    for episode in episodes:
        if not isinstance(episode, dict) or not _open_episode(episode):
            continue
        ticker = str(episode.get("ticker") or "").strip().upper()
        market = str(episode.get("market") or "").strip()
        if ticker and market:
            strategy_market.setdefault(ticker, market)
    names: list[dict[str, Any]] = [
        {"ticker": ticker, "market": market, "source": "strategy_open"}
        for ticker, market in sorted(strategy_market.items())
    ]
    seen = set(strategy_market)
    for ticker in sorted({str(item).strip().upper() for item in holdings if str(item).strip()}):
        if ticker in seen:
            continue
        market = market_for_holding(ticker)
        if not market:
            continue
        names.append({"ticker": ticker, "market": market, "source": "holding"})
        seen.add(ticker)
    return names


def _loop_batch(state: dict[str, Any]) -> dict[str, Any]:
    loops = [row for row in (state.get("loops") or []) if isinstance(row, dict)]
    markets: list[str] = []
    for row in loops:
        market = str(row.get("market_id") or "").strip()
        if market and market not in markets:
            markets.append(market)
    return {"markets": markets, "results": loops, "errors": list(state.get("errors") or [])}


def _common(state: dict[str, Any], *, action: str, explore: bool, reason: str) -> dict[str, Any]:
    payload = {
        "action": action,
        "explore": explore,
        "reason": reason,
        "priority_considered": int(state.get("priority_considered") or 0),
        "priority_fresh": int(state.get("priority_fresh") or 0),
        "attempted": list(state.get("attempted") or []),
        "loop_batch": _loop_batch(state),
    }
    early = state.get("early_stop")
    if isinstance(early, dict) and early.get("reason"):
        payload["early_stop"] = early
    return payload


def _early_stop_idle(state: dict[str, Any], *, lane: str) -> dict[str, Any] | None:
    from value_investor.ingest_lane_early_stop import hunt_should_stop, idle_payload_from_early_stop

    stop = hunt_should_stop(state)
    if stop is None:
        return None
    return idle_payload_from_early_stop(state, stop, lane=lane)


def _hunt_lane_key(lane: str, stream: int = 1) -> str:
    if lane == "sprint" and int(stream) == 2:
        return "sprint_2"
    return lane


def _finalize_hunt_slice(
    state: dict[str, Any], payload: dict[str, Any], *, lane: str
) -> dict[str, Any]:
    from value_investor.ingest_lane_early_stop import hunt_should_stop, record_hunt_slice

    lane_key = str(state.get("hunt_lane") or lane)
    record_hunt_slice(state, payload, lane=lane_key)
    stop = hunt_should_stop(state)
    if stop and str(payload.get("action") or "") == "ran":
        out = dict(payload)
        out["early_stop"] = stop
        out["stop_after_slice"] = True
        return out
    early_idle = _early_stop_idle(state, lane=lane)
    if early_idle is not None and str(payload.get("action") or "") == "idle":
        return {**payload, **early_idle}
    if isinstance(stop, dict):
        payload = dict(payload)
        payload["early_stop"] = stop
    return payload


def _budget_spent(deadline_epoch: float | None) -> bool:
    if deadline_epoch is None:
        return False
    return time.time() + MIN_SLICE_SECONDS > float(deadline_epoch)


def _sample_move_on(outcome: dict[str, Any]) -> str | None:
    """Yield a sample book when its list is done or the fetch improved nothing.

    A missing ``improved`` field keeps the old one-name behaviour so a caller
    that does not report improvement is not treated as a failed book.
    """
    if "improved" not in outcome:
        return None
    return book_move_on(
        targets=int(outcome.get("targets") or 0),
        improved=improved_count(outcome.get("improved")),
        runtime_cutoff=bool(outcome.get("runtime_cutoff")),
    )


_BUY_TIER_IDLE_REASONS = frozenset({"backlog_idle", "maintenance_idle", "no_gaps", "empty_strand"})


def _buy_tier_slot(lane: str, stream: int | None = None) -> str:
    """Resume-file name for one existing slot. Does not add a workflow."""
    if lane == "maintenance":
        return "maintenance"
    if lane == "head":
        return "head"
    if int(stream or 1) == 1:
        return "sprint"
    return f"sprint_{int(stream or 1)}"


def _continue_catalogue_buy_tier(
    state: dict[str, Any],
    payload: dict[str, Any],
    *,
    library_root: Path,
    deadline_epoch: float | None,
    slot: str,
    idle_reasons: frozenset[str] = _BUY_TIER_IDLE_REASONS,
) -> dict[str, Any]:
    """One buy or strong_buy name after the seated books are idle.

    A name that reaches filing parity, or a pass that adds no bodies, is
    yielded for the rest of this run. An improving name stays next. Hold and
    sell rows are not taken. This does not open a market or a strategy book.
    """
    if str(payload.get("action") or "") != "idle":
        return payload
    if str(payload.get("reason") or "") not in idle_reasons:
        return payload
    if _budget_spent(deadline_epoch):
        return payload
    try:
        from value_investor.catalogue_explorer import (
            catalogue_buy_tier_rows,
            load_state,
            work_catalogue_buy_toward_parity,
        )

        rows = catalogue_buy_tier_rows(load_state(library_root))
    except Exception as exc:  # noqa: BLE001 — a missing catalogue must not drop the slot
        logger.warning("Catalogue buy tier could not be read: %s", exc)
        return payload
    yielded = [str(item) for item in (state.get("buy_tier_yielded") or []) if str(item)]
    yielded_set = set(yielded)
    names = [str(row.get("t212_ticker") or "").strip() for row in rows]
    names = [ticker for ticker in names if ticker]
    resume = str(load_buy_tier_cursor(library_root, slot=slot).get("resume") or "").strip() or None
    for ticker in resume_name_order(names, resume):
        if ticker in yielded_set:
            continue
        if _budget_spent(deadline_epoch):
            break
        try:
            outcome = work_catalogue_buy_toward_parity(library_root, ticker)
        except Exception as exc:  # noqa: BLE001 — one name must not drop the slot
            logger.warning("Catalogue buy tier failed for %s: %s", ticker, exc)
            yielded.append(ticker)
            yielded_set.add(ticker)
            state["buy_tier_yielded"] = yielded
            _remember_buy_tier_cursor(
                library_root, names, ticker, stay=False, reason="error", slot=slot
            )
            continue
        parity = bool(outcome.get("filing_parity"))
        improved = int(outcome.get("improved") or 0)
        targets = int(outcome.get("targets") or 0)
        cutoff = bool(outcome.get("runtime_cutoff"))
        stay = cutoff or not (parity or improved <= 0 or targets <= 0)
        if not stay:
            yielded.append(ticker)
            yielded_set.add(ticker)
            state["buy_tier_yielded"] = yielded
        if cutoff:
            cursor_reason = "runtime_cutoff"
        elif stay:
            cursor_reason = "improving"
        elif parity:
            cursor_reason = MOVE_ON_LIST_DONE
        else:
            cursor_reason = MOVE_ON_NOTHING_IMPROVES
        _remember_buy_tier_cursor(
            library_root,
            names,
            ticker,
            stay=stay,
            reason=cursor_reason,
            slot=slot,
        )
        if targets <= 0:
            continue
        item = {
            "ticker": ticker,
            "market": "catalogue_buy_tier",
            "source": "catalogue_buy_tier",
        }
        _remember(state, item, outcome)
        ran = _common(state, action="ran", explore=False, reason="catalogue_buy_tier")
        ran.update(_ran_fields(item, outcome))
        ran["improved"] = improved
        ran["filing_parity"] = parity
        ran["move_on"] = (
            MOVE_ON_LIST_DONE if parity else (MOVE_ON_NOTHING_IMPROVES if improved <= 0 else None)
        )
        for key in ("targets_ceiling", "runtime_ceiling_seconds", "lane"):
            if key in payload:
                ran[key] = payload[key]
        return ran
    state["buy_tier_yielded"] = yielded
    return payload


def _remember_buy_tier_cursor(
    library_root: Path,
    names: list[str],
    ticker: str,
    *,
    stay: bool,
    reason: str,
    slot: str,
) -> None:
    """Keep this slot on this name, or on the name after it."""
    resume = ticker if stay else next_open_name(names, ticker)
    try:
        record_buy_tier_cursor(
            library_root,
            resume,
            reason=reason if stay else reason,
            slot=slot,
        )
    except OSError as exc:
        logger.warning("Catalogue buy-tier cursor write failed: %s", exc)


def _record_moves(library_root: Path, payload: dict[str, Any]) -> None:
    for row in payload.get("moved_on") or []:
        if not isinstance(row, dict):
            continue
        market = str(row.get("market") or "").strip()
        if not market:
            continue
        try:
            record_rotation_completed(
                library_root,
                market,
                reason=str(row.get("reason") or ""),
            )
        except OSError as exc:
            logger.warning("Rotation cursor write failed: %s", exc)


def focus_needs_fat_slot(policy: dict[str, Any], library_root: Path) -> tuple[str, bool]:
    """Head id, and whether that head still holds the fat slot.

    A failed read keeps the claim. An empty scheduler list is not a release.
    """
    from value_investor.library_ingest_cascade import evaluate_ingest_cascade
    from value_investor.library_ingest_dispatch import sprint_ingest_complete
    from value_investor.library_ingest_escalation import snapshot_library_buy_tier_filing_health

    head = str(policy.get("focus_market") or "").strip() or "euro_depth"
    try:
        health = snapshot_library_buy_tier_filing_health(
            head,
            library_root=library_root,
            policy=policy,
        )
        phase2_ready = False
        try:
            from value_investor.market_shard_phases import evaluate_market_phase

            phase2_ready = bool(
                evaluate_market_phase(head, library_root=library_root, policy=policy).get(
                    "phase2_ready"
                )
            )
        except Exception:  # noqa: BLE001
            phase2_ready = False
        cascade = evaluate_ingest_cascade(
            policy,
            head_at_parity=sprint_ingest_complete(health),
            phase2_ready=phase2_ready,
        )
        return head, bool(cascade.head_needs_fat_slot)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Slot rotation could not read the head bit: %s", exc)
        return head, True


def _seated_rotation(policy: dict[str, Any], library_root: Path) -> list[str]:
    """Head first while it needs the fat slot, then the other seated books."""
    head, head_needs = focus_needs_fat_slot(policy, library_root)
    last = str(load_rotation_cursor(library_root).get("last_completed") or "").strip() or None
    return plan_slot_rotation(
        seated_book_ids(policy),
        head=head,
        head_needs_fat_slot=head_needs,
        last_completed=last,
    )


def advance_maintenance(
    state: dict[str, Any],
    *,
    priority: list[dict[str, Any]],
    needs_fetch: NeedsFetch,
    sample_markets: list[str],
    runner: Runner,
    deadline_epoch: float | None = None,
) -> dict[str, Any]:
    """One maintenance name: a gapped holding or open, else the rotating sample."""
    if not state.get("built"):
        queue = [dict(name) for name in priority if needs_fetch(name)]
        state["built"] = True
        state["queue"] = queue
        state["sample"] = list(sample_markets)
        state["sample_i"] = 0
        state["attempted"] = []
        state["loops"] = []
        state["results"] = []
        state["errors"] = []
        state["priority_considered"] = len(priority)
        state["priority_fresh"] = len(priority) - len(queue)
    if _budget_spent(deadline_epoch):
        return _common(state, action="idle", explore=False, reason="budget_spent")

    queue = state.get("queue") or []
    while queue:
        item = queue.pop(0)
        ticker = str(item.get("ticker") or "")
        if ticker and ticker in state["attempted"]:
            continue
        outcome = runner(item, set(state["attempted"]))
        if ticker:
            state["attempted"].append(ticker)
        if int(outcome.get("targets") or 0) <= 0:
            if outcome.get("error"):
                state["errors"].append(str(outcome["error"]))
            continue
        _remember(state, item, outcome)
        payload = _common(state, action="ran", explore=False, reason="priority")
        payload.update(_ran_fields(item, outcome))
        return payload

    sample: list[str] = list(state.get("sample") or [])
    while int(state.get("sample_i") or 0) < len(sample):
        index = int(state["sample_i"])
        market = sample[index]
        item = {"ticker": None, "market": market, "source": "sample"}
        outcome = runner(item, set(state["attempted"]))
        ticker = str(outcome.get("ticker") or "")
        if int(outcome.get("targets") or 0) <= 0 or not ticker or ticker in state["attempted"]:
            if outcome.get("runtime_cutoff"):
                payload = _common(state, action="idle", explore=False, reason="runtime_cutoff")
                payload["moved_on"] = list(state.pop("_moved_now", []) or [])
                return payload
            state["sample_i"] = index + 1
            state.setdefault("_moved_now", []).append(
                {"market": market, "reason": MOVE_ON_LIST_DONE}
            )
            if outcome.get("error"):
                state["errors"].append(str(outcome["error"]))
            continue
        state["attempted"].append(ticker)
        item["ticker"] = ticker
        _remember(state, item, outcome)
        move = _sample_move_on(outcome)
        moved_now: list[dict[str, str]] = list(state.pop("_moved_now", []) or [])
        if move:
            state["sample_i"] = index + 1
            moved_now.append({"market": market, "reason": move})
        payload = _common(state, action="ran", explore=False, reason="sample")
        payload.update(_ran_fields(item, outcome))
        payload["move_on"] = move
        payload["moved_on"] = moved_now
        return payload
    payload = _common(state, action="idle", explore=False, reason="maintenance_idle")
    payload["moved_on"] = list(state.pop("_moved_now", []) or [])
    return payload


def _remember(state: dict[str, Any], item: dict[str, Any], outcome: dict[str, Any]) -> None:
    loop = outcome.get("loop")
    if isinstance(loop, dict):
        state.setdefault("loops", []).append(loop)
    state.setdefault("results", []).append(
        {
            "source": item.get("source"),
            "market": outcome.get("market") or item.get("market"),
            "ticker": outcome.get("ticker") or item.get("ticker"),
            "seconds": outcome.get("seconds"),
            "runtime_cutoff": bool(outcome.get("runtime_cutoff")),
        }
    )


def _ran_fields(item: dict[str, Any], outcome: dict[str, Any]) -> dict[str, Any]:
    return {
        "ticker": outcome.get("ticker") or item.get("ticker"),
        "market": outcome.get("market") or item.get("market"),
        "source": item.get("source"),
        "seconds": outcome.get("seconds"),
    }


def advance_sprint(
    state: dict[str, Any],
    *,
    stream: int,
    ceiling: int,
    runtime_ceiling: float,
    runner: Callable[[set[str]], dict[str, Any]],
    deadline_epoch: float | None = None,
    explore_when_empty: bool = False,
) -> dict[str, Any]:
    """One spare-stream name, stopping at the existing name ceiling or the clock."""
    state.setdefault("attempted", [])
    state.setdefault("loops", [])
    state.setdefault("errors", [])
    ceilings = {
        "targets_ceiling": int(ceiling),
        "runtime_ceiling_seconds": float(runtime_ceiling),
    }
    if _budget_spent(deadline_epoch):
        payload = _common(state, action="idle", explore=False, reason="budget_spent")
        payload.update(ceilings)
        return payload
    if len(state["attempted"]) >= max(0, int(ceiling)):
        payload = _common(state, action="idle", explore=False, reason="ceiling")
        payload.update(ceilings)
        return payload
    outcome = runner(set(state["attempted"]))
    for ticker in outcome.get("also_attempted") or []:
        token = str(ticker or "")
        if token and token not in state["attempted"]:
            state["attempted"].append(token)
    moved_now = _yield_markets(
        state,
        outcome.get("exhausted_markets") or [],
        reason=MOVE_ON_LIST_DONE,
    )
    if int(outcome.get("targets") or 0) <= 0 or not outcome.get("ticker"):
        if outcome.get("error"):
            state["errors"].append(str(outcome["error"]))
        if outcome.get("runtime_cutoff"):
            payload = _common(state, action="idle", explore=False, reason="runtime_cutoff")
            payload.update(ceilings)
            payload["moved_on"] = moved_now
            return payload
        payload = _common(
            state,
            action="idle",
            explore=bool(explore_when_empty),
            reason="backlog_idle",
        )
        payload.update(ceilings)
        payload["moved_on"] = moved_now
        return payload
    ticker = str(outcome["ticker"])
    if ticker not in state["attempted"]:
        state["attempted"].append(ticker)
    item = {
        "ticker": ticker,
        "market": outcome.get("market"),
        "source": "sprint",
    }
    _remember(state, item, outcome)
    move = None
    if "improved" in outcome:
        move = book_move_on(
            targets=int(outcome.get("targets") or 0),
            improved=improved_count(outcome.get("improved")),
            runtime_cutoff=bool(outcome.get("runtime_cutoff")),
        )
    if move:
        moved_now.extend(_yield_markets(state, [outcome.get("market")], reason=move))
    payload = _common(state, action="ran", explore=False, reason="sprint")
    payload.update(ceilings)
    payload.update(_ran_fields(item, outcome))
    payload["move_on"] = move
    payload["moved_on"] = moved_now
    return payload


def _yield_markets(state: dict[str, Any], markets: Any, *, reason: str) -> list[dict[str, str]]:
    yielded = state.setdefault("yielded_markets", [])
    moved: list[dict[str, str]] = []
    for raw in markets or []:
        market = str(raw or "").strip()
        if not market or market in yielded:
            continue
        yielded.append(market)
        moved.append({"market": market, "reason": reason})
    return moved


def finish_maintenance_hunt(state: dict[str, Any], *, library_root: Path) -> dict[str, Any]:
    """Record the slot and advance the sample cursor. Does not enable matrix."""
    from value_investor.library_maintenance_capacity import (
        load_maintenance_capacity,
        record_maintenance_capacity_sample,
        review_maintenance_capacity,
    )
    from value_investor.library_maintenance_stagger import write_maintenance_slot_cursor

    root = Path(library_root)
    results = [row for row in (state.get("results") or []) if isinstance(row, dict)]
    sample_markets: list[str] = []
    for row in results:
        if row.get("source") != "sample":
            continue
        market = str(row.get("market") or "")
        if market and market not in sample_markets:
            sample_markets.append(market)
    cursor_written = False
    if sample_markets:
        write_maintenance_slot_cursor(
            root,
            last_head=sample_markets[-1],
            selected=sample_markets,
            deferred=[],
        )
        cursor_written = True
    recorded = False
    if results:
        outcome = {
            "run_at": datetime.now(UTC).isoformat(),
            "results": [
                {
                    "used_seconds": row.get("seconds"),
                    "targets": [row.get("ticker")] if row.get("ticker") else [],
                    "runtime_cutoff": bool(row.get("runtime_cutoff")),
                }
                for row in results
            ],
            "markets": sample_markets,
            "configured_markets": list(state.get("sample") or []),
            "deferred_markets": [],
            "stagger": {"max_markets_when_crowded": 3, "staggered": True},
            "errors": list(state.get("errors") or []),
        }
        record_maintenance_capacity_sample(root, outcome)
        review_maintenance_capacity(root, apply=True)
        recorded = True
    capacity = load_maintenance_capacity(root)
    matrix = capacity.get("matrix_parallel") if isinstance(capacity, dict) else {}
    enabled = bool((matrix or {}).get("enabled"))
    from value_investor.ingest_lane_early_stop import hunt_run_early_stop, write_lane_run_summary

    early_stop = hunt_run_early_stop(state)
    names_processed = int(state.get("run_names_processed") or 0)
    try:
        write_lane_run_summary(
            lane="maintenance",
            early_stop=early_stop,
            names_processed=names_processed,
            path=root / "ingest_lane_last_run.json",
        )
    except OSError as exc:
        logger.warning("Ingest lane run summary write failed: %s", exc)
    return {
        "cursor_written": cursor_written,
        "capacity_recorded": recorded,
        "matrix_parallel_enabled": enabled,
        "last_head": sample_markets[-1] if sample_markets else None,
        "early_stop": early_stop,
        "names_processed": names_processed,
    }


def _coverage_needs_fetch(name: dict[str, Any], *, library_root: Path, data_dir: Path) -> bool:
    ticker = str(name.get("ticker") or "")
    market = str(name.get("market") or "")
    try:
        if market == "ftse350":
            from value_investor.research.filings import filings_index_coverage

            coverage = filings_index_coverage(
                data_dir / "research" / ticker / "sources" / "filings"
            )
            return filing_coverage_needs_fetch(coverage)
        from value_investor.library_ingest_loop import _filing_coverage_for_ticker

        coverage = _filing_coverage_for_ticker(
            ticker,
            library_root=library_root,
            market_id=market,
        )
        return filing_coverage_needs_fetch(coverage)
    except Exception as exc:  # noqa: BLE001 — a lookup failure still visits the name
        logger.warning("Filing coverage lookup failed for %s/%s: %s", market, ticker, exc)
        return True


def _load_priority(data_dir: Path) -> list[dict[str, Any]]:
    from value_investor.decision_input_inventory import load_paper_holdings
    from value_investor.storage import read_json

    holdings = sorted(load_paper_holdings())
    path = data_dir / "strategy_book_observe.json"
    episodes: list[dict[str, Any]] = []
    if path.exists():
        try:
            payload = read_json(path)
        except (OSError, ValueError, TypeError):
            payload = {}
        if isinstance(payload, dict) and isinstance(payload.get("episodes"), list):
            episodes = [row for row in payload["episodes"] if isinstance(row, dict)]
    return build_priority_names(holdings=holdings, episodes=episodes)


def _remaining(deadline_epoch: float | None, fallback: float) -> float:
    if deadline_epoch is None:
        return max(1.0, float(fallback))
    return max(1.0, float(deadline_epoch) - time.time())


def _maintenance_runner(
    item: dict[str, Any],
    exclude: set[str],
    *,
    library_root: Path,
    max_bodies: int,
    deadline_epoch: float | None,
    slot_runtime: float,
    claim_markets: set[str] | None = None,
) -> dict[str, Any]:
    from value_investor.ingest_loop import run_weekday_ingest_loop
    from value_investor.library_ingest_loop import run_library_ingest_loop

    runtime = _remaining(deadline_epoch, slot_runtime)
    market = str(item.get("market") or "")
    ticker = str(item.get("ticker") or "")
    claim_markets = {str(name) for name in (claim_markets or set()) if str(name).strip()}
    started = time.perf_counter()
    if item.get("source") == "sample" and market in claim_markets:
        result = run_library_ingest_loop(
            market,
            library_root=library_root,
            max_targets=1,
            max_runtime_seconds=runtime,
            max_bodies=max_bodies,
            discovery_scan=False,
        )
        return _loop_slice_payload(result, market, started=started)
    if item.get("source") == "sample":
        chosen = _next_library_gap_ticker(market, library_root=library_root, exclude=exclude)
        if not chosen:
            return {"targets": 0, "market": market}
        ticker = chosen
    if not ticker:
        return {"targets": 0, "market": market}
    if market == "ftse350":
        result = run_weekday_ingest_loop(
            pin_tickers=[ticker],
            max_targets=1,
            max_runtime_seconds=runtime,
            max_bodies=max_bodies,
            market="ftse350",
        )
        summary = getattr(result, "ingest_summary", None)
        targets = []
        if summary is not None:
            for target in getattr(summary, "targets", None) or []:
                token = getattr(target, "ticker", None)
                if token is None and isinstance(target, dict):
                    token = target.get("ticker")
                if token:
                    targets.append(str(token))
        loop = result.to_dict()
        loop["market_id"] = "ftse350"
        got = len(targets)
        return {
            "targets": got,
            "ticker": targets[0] if targets else ticker,
            "market": market,
            "seconds": round(time.perf_counter() - started, 3),
            "loop": loop,
            "runtime_cutoff": bool(getattr(result, "partial", False)),
        }
    result = run_library_ingest_loop(
        market,
        library_root=library_root,
        max_targets=1,
        max_runtime_seconds=runtime,
        max_bodies=max_bodies,
        pin_tickers=[ticker],
        discovery_scan=False,
        maintenance_mode=True,
    )
    loop = result.to_dict()
    targets = [str(token) for token in (loop.get("targets") or []) if token]
    payload = {
        "targets": len(targets),
        "ticker": targets[0] if targets else "",
        "market": market,
        "seconds": round(result.used_seconds or (time.perf_counter() - started), 3),
        "loop": loop,
        "runtime_cutoff": bool(result.runtime_cutoff),
    }
    if "improved" in loop:
        payload["improved"] = improved_count(loop.get("improved"))
    return payload


def _next_library_gap_ticker(
    market: str,
    *,
    library_root: Path,
    exclude: set[str],
) -> str | None:
    from value_investor.library_ingest_loop import (
        load_library_buy_tier_reports,
        select_library_ingest_targets,
    )

    reports = load_library_buy_tier_reports(library_root, market)
    if not reports:
        return None
    blocked = {token.upper() for token in exclude}
    chosen = select_library_ingest_targets(
        reports,
        library_root=library_root,
        market_id=market,
        max_targets=min(60, len(blocked) + 5),
        gap_only=True,
    )
    for target in chosen:
        if str(target.ticker).upper() not in blocked:
            return str(target.ticker)
    return None


def _sample_markets(
    *,
    library_root: Path,
    policy_path: Path,
    markets: list[str] | None,
) -> list[str]:
    from value_investor.agent_model_policy import load_policy

    if markets:
        return list(markets)
    policy = load_policy(policy_path)
    return _seated_rotation(policy, library_root)


def maintenance_slice(
    state: dict[str, Any],
    *,
    library_root: Path,
    policy_path: Path,
    data_dir: Path,
    markets: list[str] | None,
    max_bodies: int,
    slot_runtime: float,
    deadline_epoch: float | None,
) -> dict[str, Any]:
    early_idle = _early_stop_idle(state, lane="maintenance")
    if early_idle is not None:
        early_idle["lane"] = "maintenance"
        early_idle["runtime_ceiling_seconds"] = float(slot_runtime)
        return early_idle
    if not state.get("built"):
        priority = _load_priority(data_dir)
        sample = _sample_markets(
            library_root=library_root,
            policy_path=policy_path,
            markets=markets,
        )

        def needs_fetch(name: dict[str, Any]) -> bool:
            return _coverage_needs_fetch(name, library_root=library_root, data_dir=data_dir)

    else:
        priority = []
        sample = []

        def needs_fetch(name: dict[str, Any]) -> bool:
            del name
            return False

    if "claim_markets" not in state:
        upcoming = list(state.get("sample") or []) if state.get("built") else list(sample)
        if not upcoming:
            state["claim_markets"] = []
        else:
            from value_investor.agent_model_policy import load_policy

            head, head_needs = focus_needs_fat_slot(load_policy(policy_path), library_root)
            state["claim_markets"] = [head] if head_needs else []

    def runner(item: dict[str, Any], exclude: set[str]) -> dict[str, Any]:
        return _maintenance_runner(
            item,
            exclude,
            library_root=library_root,
            max_bodies=max_bodies,
            deadline_epoch=deadline_epoch,
            slot_runtime=slot_runtime,
            claim_markets=set(state.get("claim_markets") or []),
        )

    payload = advance_maintenance(
        state,
        priority=priority,
        needs_fetch=needs_fetch,
        sample_markets=sample,
        runner=runner,
        deadline_epoch=deadline_epoch,
    )
    _record_moves(library_root, payload)
    payload["lane"] = "maintenance"
    payload["runtime_ceiling_seconds"] = float(slot_runtime)
    payload = _continue_catalogue_buy_tier(
        state,
        payload,
        library_root=library_root,
        deadline_epoch=deadline_epoch,
        slot=_buy_tier_slot("maintenance"),
    )
    state.setdefault("hunt_lane", "maintenance")
    return _finalize_hunt_slice(state, payload, lane="maintenance")


def plan_sprint_from_disk(
    *,
    library_root: Path,
    policy_path: Path,
    stream: int,
    markets: list[str] | None,
    max_targets: int,
    max_runtime_seconds: float,
    head_idle: bool,
) -> dict[str, Any]:
    """Same scheduler decision the sprint command uses, for one-name slices."""
    from value_investor.agent_model_policy import load_policy
    from value_investor.library_ingest_cascade import filing_names_unfilled
    from value_investor.library_ingest_dispatch import (
        list_library_ingest_parallel_sprint_markets,
        sprint_expansion_market_order,
        sprint_ingest_complete,
    )
    from value_investor.library_ingest_escalation import snapshot_library_buy_tier_filing_health
    from value_investor.library_ingest_scheduler import evaluate_scheduler, load_runtime_state
    from value_investor.library_ingest_sprint import parallel_sprint_markets_needing_ingest

    try:
        from value_investor.library_ingest_maintenance import reconcile_parallel_sprint_queues

        reconcile_parallel_sprint_queues(library_root=library_root, policy_path=policy_path)
    except Exception as exc:  # noqa: BLE001 — reconcile is best-effort, as in the sprint command
        logger.warning("Parallel sprint queue reconcile failed: %s", exc)

    policy = load_policy(policy_path)
    head_id = str(policy.get("focus_market") or "").strip() or "euro_depth"
    head_health = snapshot_library_buy_tier_filing_health(
        head_id, library_root=library_root, policy=policy
    )
    phase2_ready = False
    try:
        from value_investor.market_shard_phases import evaluate_market_phase

        phase2_ready = bool(
            evaluate_market_phase(head_id, library_root=library_root, policy=policy).get(
                "phase2_ready"
            )
        )
    except Exception:  # noqa: BLE001
        phase2_ready = False
    needing = markets or parallel_sprint_markets_needing_ingest(
        library_root=library_root,
        policy=policy,
        parallel_stream=stream,
    )
    if markets is None:
        seated = list_library_ingest_parallel_sprint_markets(policy=policy, parallel_stream=stream)
        for name in sprint_expansion_market_order(policy):
            if not name or name == head_id or name in seated:
                continue
            health = snapshot_library_buy_tier_filing_health(
                name, library_root=library_root, policy=policy
            )
            if not sprint_ingest_complete(health) and name not in needing:
                needing = list(dict.fromkeys([*needing, name]))
    unfilled_by_market: dict[str, int] = {}
    for market_id in needing:
        spare_health = snapshot_library_buy_tier_filing_health(
            market_id, library_root=library_root, policy=policy
        )
        unfilled_by_market[market_id] = filing_names_unfilled(spare_health)
    head_open = not sprint_ingest_complete(head_health)
    decision = evaluate_scheduler(
        stream,
        policy=policy,
        head_at_parity=not head_open,
        needing_markets=list(needing),
        requested_targets=max_targets,
        requested_runtime=max_runtime_seconds,
        head_in_progress=False if head_idle else None,
        phase2_ready=phase2_ready,
        leftover_state=load_runtime_state(library_root / "ingest_cascade_runtime.json"),
        head_unfilled_names=filing_names_unfilled(head_health) if head_open else 0,
        unfilled_by_market=unfilled_by_market,
    )
    ceiling = min(int(decision.max_targets), int(max_targets))
    runtime = min(float(decision.max_runtime_seconds), float(max_runtime_seconds))
    action = decision.action
    code = decision.code
    walk = [str(market) for market in decision.markets if str(market).strip()]
    head, head_needs = focus_needs_fat_slot(policy, library_root)
    claim_head = False
    # A short book used to shrink this slot to a few seconds. Keep the workflow
    # window and walk the other seated books inside it. Explicit market lists
    # stay as the caller wrote them. An empty scheduler list still claims the
    # head while head_needs_fat_slot is true.
    if (
        markets is None
        and action in {"run", "skip"}
        and (action == "run" or code in {"no_gaps", "empty_strand"})
    ):
        walk = _seated_rotation(policy, library_root)
        if walk and action == "skip":
            action = "run"
        if action == "run" and walk:
            code = "slot_rotation"
            ceiling = int(max_targets)
            runtime = float(max_runtime_seconds)
            claim_head = bool(head_needs and walk[0] == head)
    return {
        "action": action,
        "code": code,
        "markets": walk,
        "max_targets": ceiling,
        "max_runtime_seconds": runtime,
        "reason": decision.reason,
        "head_market": head,
        "claim_head": claim_head,
    }


def _loop_slice_payload(
    result: Any,
    market: str,
    *,
    started: float,
    exhausted: list[str] | None = None,
) -> dict[str, Any]:
    loop = result.to_dict()
    targets = [str(token) for token in (loop.get("targets") or []) if token]
    payload = {
        "targets": len(targets),
        "ticker": targets[0] if targets else "",
        "market": market,
        "seconds": round(
            float(getattr(result, "used_seconds", 0) or (time.perf_counter() - started)),
            3,
        ),
        "loop": loop,
        "runtime_cutoff": bool(
            getattr(result, "runtime_cutoff", False) or loop.get("runtime_cutoff")
        ),
        "also_attempted": [],
        "exhausted_markets": list(exhausted or []),
    }
    if "improved" in loop:
        payload["improved"] = improved_count(loop.get("improved"))
    return payload


def _fetch_one_sprint(
    markets: list[str],
    exclude: set[str],
    *,
    library_root: Path,
    max_bodies: int,
    deadline_epoch: float | None,
    runtime_ceiling: float,
    skip_markets: set[str] | None = None,
    claim_markets: set[str] | None = None,
) -> dict[str, Any]:
    from value_investor.library_ingest_loop import run_library_ingest_loop

    skipped: list[str] = []
    exhausted: list[str] = []
    blocked = {token.upper() for token in exclude}
    skip = {str(market) for market in (skip_markets or set()) if str(market).strip()}
    claim = {str(market) for market in (claim_markets or set()) if str(market).strip()}
    for market in markets:
        if market in skip:
            continue
        if _budget_spent(deadline_epoch):
            break
        if market in claim:
            started = time.perf_counter()
            result = run_library_ingest_loop(
                market,
                library_root=library_root,
                max_targets=1,
                max_runtime_seconds=_remaining(deadline_epoch, runtime_ceiling),
                max_bodies=max_bodies,
                discovery_scan=False,
            )
            payload = _loop_slice_payload(result, market, started=started)
            if int(payload["targets"]) <= 0 and not payload["runtime_cutoff"]:
                payload["exhausted_markets"] = [market]
            return payload
        while len(skipped) < 30:
            ticker = _next_library_gap_ticker(
                market,
                library_root=library_root,
                exclude=blocked,
            )
            if not ticker:
                exhausted.append(market)
                break
            started = time.perf_counter()
            result = run_library_ingest_loop(
                market,
                library_root=library_root,
                max_targets=1,
                max_runtime_seconds=_remaining(deadline_epoch, runtime_ceiling),
                max_bodies=max_bodies,
                pin_tickers=[ticker],
                discovery_scan=False,
            )
            loop = result.to_dict()
            targets = [str(token) for token in (loop.get("targets") or []) if token]
            if not targets:
                skipped.append(ticker)
                blocked.add(ticker.upper())
                continue
            payload = {
                "targets": len(targets),
                "ticker": targets[0],
                "market": market,
                "seconds": round(result.used_seconds or (time.perf_counter() - started), 3),
                "loop": loop,
                "runtime_cutoff": bool(result.runtime_cutoff),
                "also_attempted": skipped,
                "exhausted_markets": exhausted,
            }
            if "improved" in loop:
                payload["improved"] = improved_count(loop.get("improved"))
            return payload
    return {"targets": 0, "also_attempted": skipped, "exhausted_markets": exhausted}


def sprint_slice(
    state: dict[str, Any],
    *,
    library_root: Path,
    policy_path: Path,
    stream: int,
    markets: list[str] | None,
    max_targets: int,
    max_runtime_seconds: float,
    max_bodies: int,
    head_idle: bool,
    deadline_epoch: float | None,
    planner: Callable[[], dict[str, Any]] | None = None,
    fetch_one: Callable[[list[str], set[str], float], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    state.setdefault("hunt_lane", _hunt_lane_key("sprint", stream))
    early_idle = _early_stop_idle(state, lane="sprint")
    if early_idle is not None:
        early_idle["lane"] = "sprint"
        return early_idle
    if not state.get("planned"):
        plan = (
            planner()
            if planner is not None
            else plan_sprint_from_disk(
                library_root=library_root,
                policy_path=policy_path,
                stream=stream,
                markets=markets,
                max_targets=max_targets,
                max_runtime_seconds=max_runtime_seconds,
                head_idle=head_idle,
            )
        )
        plan["max_targets"] = min(int(plan.get("max_targets") or 0), int(max_targets))
        plan["max_runtime_seconds"] = min(
            float(plan.get("max_runtime_seconds") or 0.0),
            float(max_runtime_seconds),
        )
        state["planned"] = True
        state["plan"] = plan
        state.setdefault("attempted", [])
        state.setdefault("loops", [])
    plan = state.get("plan") or {}
    ceiling = int(plan.get("max_targets") or 0)
    runtime_ceiling = float(plan.get("max_runtime_seconds") or max_runtime_seconds)
    if str(plan.get("action") or "") != "run":
        code = str(plan.get("code") or plan.get("action") or "skip")
        payload = _common(
            state,
            action="idle",
            explore=int(stream) in (1, 2) and code in EXPLORE_SKIP_CODES,
            reason=code,
        )
        payload["targets_ceiling"] = ceiling
        payload["runtime_ceiling_seconds"] = runtime_ceiling
        payload["lane"] = "sprint"
        return _finalize_hunt_slice(
            state,
            _continue_catalogue_buy_tier(
                state,
                payload,
                library_root=library_root,
                deadline_epoch=deadline_epoch,
                slot=_buy_tier_slot("sprint", stream),
            ),
            lane="sprint",
        )

    def runner(exclude: set[str]) -> dict[str, Any]:
        if fetch_one is not None:
            return fetch_one(list(plan.get("markets") or []), exclude, runtime_ceiling)
        claim_markets = set()
        if plan.get("claim_head") and plan.get("head_market"):
            claim_markets.add(str(plan["head_market"]))
        return _fetch_one_sprint(
            list(plan.get("markets") or []),
            exclude,
            library_root=library_root,
            max_bodies=max_bodies,
            deadline_epoch=deadline_epoch,
            runtime_ceiling=runtime_ceiling,
            skip_markets=set(state.get("yielded_markets") or []),
            claim_markets=claim_markets,
        )

    payload = advance_sprint(
        state,
        stream=stream,
        ceiling=ceiling,
        runtime_ceiling=runtime_ceiling,
        runner=runner,
        deadline_epoch=deadline_epoch,
        explore_when_empty=int(stream) in (1, 2),
    )
    _record_moves(library_root, payload)
    payload["lane"] = "sprint"
    payload = _continue_catalogue_buy_tier(
        state,
        payload,
        library_root=library_root,
        deadline_epoch=deadline_epoch,
        slot=_buy_tier_slot("sprint", stream),
    )
    return _finalize_hunt_slice(state, payload, lane="sprint")


def continue_after_head_slot(
    *,
    library_root: Path,
    policy_path: Path,
    budget_seconds: float,
    head_summary: dict[str, Any],
    max_bodies: int = 20,
) -> dict[str, Any]:
    """Walk the other seated books, then the catalogue buy tier.

    The head pass already ran. A cutoff means that window is spent. Otherwise
    a finished or unimproved head book is moved on from, and the same job
    keeps its remaining seconds. Once the seated roster has been walked, the
    leftover window works Trading 212 names already screened buy or strong_buy
    toward filing parity. Euro depth still has first claim while the fat slot
    is on. This does not open a market or a strategy book and it does not
    start another workflow.
    """
    from value_investor.agent_model_policy import load_policy

    summary = head_summary if isinstance(head_summary, dict) else {}
    if summary.get("runtime_cutoff"):
        return {
            "action": "idle",
            "reason": "runtime_cutoff",
            "visits": [],
            "moved_on": [],
            "lane": "head",
        }
    used = float(summary.get("used_seconds") or 0.0)
    remaining = max(0.0, float(budget_seconds) - used)
    policy = load_policy(policy_path)
    order = _seated_rotation(policy, library_root)
    done = str(summary.get("market_id") or "").strip()
    raw_targets = summary.get("targets") or []
    target_n = len(raw_targets) if isinstance(raw_targets, list) else int(raw_targets or 0)
    improved = improved_count(summary.get("improved")) if "improved" in summary else None
    move = book_move_on(targets=target_n, improved=improved, runtime_cutoff=False)
    moved: list[dict[str, str]] = []
    if move and done:
        try:
            record_rotation_completed(library_root, done, reason=move)
        except OSError as exc:
            logger.warning("Rotation cursor write failed: %s", exc)
        moved.append({"market": done, "reason": move})
        order = [market for market in order if market != done]

    def run_book(market: str, seconds_left: float) -> dict[str, Any]:
        from value_investor.library_ingest_loop import run_library_ingest_loop

        started = time.perf_counter()
        try:
            result = run_library_ingest_loop(
                market,
                library_root=library_root,
                max_targets=FULL_STREAM_TARGETS,
                max_runtime_seconds=max(1.0, seconds_left),
                max_bodies=max_bodies,
                discovery_scan=False,
            )
        except Exception as exc:  # noqa: BLE001 — one book must not drop the slot
            logger.warning("Slot rotation failed for %s: %s", market, exc)
            return {
                "targets": 0,
                "improved": 0,
                "runtime_cutoff": False,
                "seconds": 0.0,
                "error": str(exc),
            }
        loop = result.to_dict()
        return {
            "targets": len(loop.get("targets") or []),
            "improved": improved_count(loop.get("improved")),
            "runtime_cutoff": bool(loop.get("runtime_cutoff")),
            "seconds": float(loop.get("used_seconds") or (time.perf_counter() - started)),
        }

    walked = walk_slot_books(
        order,
        run_book=run_book,
        budget_seconds=remaining,
        requested_targets=FULL_STREAM_TARGETS,
    )
    for row in walked.get("moved_on") or []:
        market = str(row.get("market") or "").strip()
        reason = str(row.get("reason") or "")
        if not market:
            continue
        try:
            record_rotation_completed(library_root, market, reason=reason)
        except OSError as exc:
            logger.warning("Rotation cursor write failed: %s", exc)
        moved.append({"market": market, "reason": reason})
    walked["moved_on"] = moved
    walked["lane"] = "head"
    if seated_walk_continues_to_buy_tier(str(walked.get("reason") or "")):
        buy = _catalogue_buy_tier_after_seated(
            library_root,
            budget_seconds=float(walked.get("remaining_seconds") or 0.0),
        )
        walked["catalogue_buy_tier"] = buy
        if buy.get("action") == "ran":
            walked["action"] = "ran"
        if str(buy.get("reason") or "") == "runtime_cutoff":
            walked["reason"] = "runtime_cutoff"
        walked["spent_seconds"] = float(walked.get("spent_seconds") or 0.0) + float(
            buy.get("spent_seconds") or 0.0
        )
        walked["remaining_seconds"] = buy.get("remaining_seconds", walked.get("remaining_seconds"))
    return walked


def _catalogue_buy_tier_after_seated(
    library_root: Path,
    *,
    budget_seconds: float,
) -> dict[str, Any]:
    """Buy and strong_buy names in the window the seated walk left over."""
    from value_investor.catalogue_explorer import (
        catalogue_buy_tier_rows,
        load_state,
        work_catalogue_buy_toward_parity,
    )

    try:
        rows = catalogue_buy_tier_rows(load_state(library_root))
    except Exception as exc:  # noqa: BLE001 — a missing catalogue must not drop the slot
        logger.warning("Catalogue buy tier could not be read: %s", exc)
        return {
            "action": "idle",
            "reason": "buy_tier_idle",
            "book": "catalogue_buy_tier",
            "visits": [],
            "moved_on": [],
            "spent_seconds": 0.0,
            "remaining_seconds": max(0.0, float(budget_seconds)),
        }
    names = [str(row.get("t212_ticker") or "") for row in rows]
    names = [ticker for ticker in names if ticker]
    slot = _buy_tier_slot("head")
    resume = str(load_buy_tier_cursor(library_root, slot=slot).get("resume") or "").strip() or None
    ordered = resume_name_order(names, resume)

    def run_name(ticker: str, seconds_left: float) -> dict[str, Any]:
        del seconds_left
        try:
            return work_catalogue_buy_toward_parity(library_root, ticker)
        except Exception as exc:  # noqa: BLE001 — one name must not drop the slot
            logger.warning("Catalogue buy tier failed for %s: %s", ticker, exc)
            return {
                "targets": 0,
                "improved": 0,
                "filing_parity": False,
                "runtime_cutoff": False,
                "seconds": 0.0,
                "error": str(exc),
            }

    walked = walk_catalogue_buy_tier(
        ordered,
        run_name=run_name,
        budget_seconds=budget_seconds,
    )
    _store_buy_tier_walk_cursor(library_root, names, walked, slot=slot)
    return walked


def _store_buy_tier_walk_cursor(
    library_root: Path,
    names: list[str],
    walked: dict[str, Any],
    *,
    slot: str,
) -> None:
    """Persist the name this slot should pick up. Does not write another slot."""
    visits = [row for row in (walked.get("visits") or []) if isinstance(row, dict)]
    reason = str(walked.get("reason") or "")
    if not visits:
        return
    last = str(visits[-1].get("name") or "")
    stay = reason == "runtime_cutoff" or not visits[-1].get("move_on")
    resume = last if stay else next_open_name(names, last)
    stored_reason = reason if stay else str(visits[-1].get("move_on") or reason)
    try:
        record_buy_tier_cursor(library_root, resume, reason=stored_reason, slot=slot)
    except OSError as exc:
        logger.warning("Catalogue buy-tier cursor write failed: %s", exc)

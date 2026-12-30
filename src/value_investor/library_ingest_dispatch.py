"""Library ingest dispatch: filing-parity sprint vs daily maintenance (FTSE parity)."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from value_investor.agent_model_policy import DEFAULT_POLICY_PATH, load_policy
from value_investor.data_library import DEFAULT_LIBRARY_ROOT
from value_investor.library_ingest_cascade import (
    KIND_FILING_BODY,
    evaluate_ingest_cascade,
    filing_names_unfilled,
    priority_slot_width,
)
from value_investor.library_ingest_escalation import (
    library_ingest_filing_gaps,
    snapshot_library_buy_tier_filing_health,
)
from value_investor.market_shard_phases import evaluate_market_phase
from value_investor.storage import read_json, write_json

logger = logging.getLogger(__name__)

DEFAULT_MARKET_ID = "euro_depth"
DEFAULT_DISPATCH_PATH = Path("docs/data/library/euro_ingest_dispatch.json")

# Parallel sprint streams (non-focus): stream 1 at +30 min, stream 2 at +60 min vs focus.
PARALLEL_SPRINT_POLICY_KEYS: dict[int, str] = {
    1: "ingest_parallel_sprint",
    2: "ingest_parallel_sprint_2",
}

MODE_SPRINT = "sprint"
MODE_MAINTENANCE = "maintenance"
MODE_EXHAUSTED = "exhausted"
# Deprecated alias — parity met maps to maintenance (daily scan+deepen), not zero ingest.
MODE_IDLE = MODE_MAINTENANCE

# Same learning-phase numbers as live FTSE ingest-loop.yml / ingest-scan-then-target.md.
FTSE_MAINTENANCE_MAX_TARGETS = 62
FTSE_MAINTENANCE_MAX_BODIES = 40
FTSE_MAINTENANCE_MAX_RUNTIME_SECONDS = 7200.0
FTSE_MAINTENANCE_MAX_DAILY_SUCCESSES = 8

# Head job clock for names-that-fit. Matches euro-ingest-loop.yml schedule default.
HEAD_SPRINT_RUNTIME_SECONDS = 5400.0

SPRINT_CONFIG: dict[str, Any] = {
    "max_daily_successes": 4,
    # Job ceiling for one head strand. Not a reserved width: dispatch sizes
    # max_targets to the priority slot (unused names are not held).
    "max_targets": 24,
    "cron_morning": True,
    "cron_afternoon": True,
    "cron_midafternoon": True,
    "cron_evening": True,
    "cron_ladder_weekday": True,
    # Focus-only: euro-ingest-loop stays on; shared library-ingest-maintenance
    # crons are OR'd back on in enrich when maintenance_markets is nonempty.
    "cron_maintenance": False,
}

MAINTENANCE_CONFIG: dict[str, Any] = {
    "max_daily_successes": FTSE_MAINTENANCE_MAX_DAILY_SUCCESSES,
    "max_targets": FTSE_MAINTENANCE_MAX_TARGETS,
    "cron_morning": False,
    "cron_afternoon": False,
    "cron_midafternoon": False,
    "cron_evening": False,
    "cron_ladder_weekday": True,
    "cron_maintenance": True,
}

# Leftover thin/IWB parked — stop fruitless sprints; keep FTSE-volume maintenance
# so unparked names still pick up new reports. True raw parity is unchanged.
EXHAUSTED_CONFIG: dict[str, Any] = {
    "max_daily_successes": FTSE_MAINTENANCE_MAX_DAILY_SUCCESSES,
    "max_targets": FTSE_MAINTENANCE_MAX_TARGETS,
    "cron_morning": False,
    "cron_afternoon": False,
    "cron_midafternoon": False,
    "cron_evening": False,
    "cron_ladder_weekday": True,
    "cron_maintenance": True,
}

INGEST_EXHAUSTED_MARKETS_KEY = "ingest_exhausted_markets"

EURO_INGEST_CRON_TITLES = {
    # Peak slots: Mon–Sat (skip Sunday quiet-bundle morning). Off-peak: daily.
    "morning": "Euro ingest loop (Mon-Sat morning)",
    "afternoon": "Euro ingest loop (Mon-Sat afternoon)",
    "midafternoon": "Euro ingest loop (daily mid-afternoon)",
    "evening": "Euro ingest loop (daily evening)",
    "ladder_weekday": "FTSE orchestrator (weekday ladder)",
    "maintenance": "Library ingest maintenance (Mon-Sat morning)",
    "maintenance_afternoon": "Library ingest maintenance (Mon-Sat afternoon)",
    "maintenance_midafternoon": "Library ingest maintenance (daily mid-afternoon)",
    "maintenance_evening": "Library ingest maintenance (daily evening)",
}


def ingest_parity_met(health: dict[str, Any]) -> bool:
    """True when buy-tier filing quality matches the live FTSE maintenance bar.

    Every library market uses the same gate: unmeasured, zero-body, thin-body,
    and ``indexed_without_body`` must all be zero. ``ftse_equivalent`` only
    changes *measurement* (canonical-only coverage), not the quality bar.
    Parked leftover thin/IWB names do **not** count as parity — they stop
    sprint via ``sprint_ingest_complete`` and join maintenance for unparked
    names via ``ingest_exhausted_markets``.
    """
    if library_ingest_filing_gaps(health) != 0:
        return False
    return (
        int(health.get("thin_body_buy_tier") or 0) == 0
        and int(health.get("indexed_without_body") or 0) == 0
    )


def sprint_ingest_complete(health: dict[str, Any]) -> bool:
    """True when automated sprint should stop (raw parity or leftover gaps parked)."""
    if ingest_parity_met(health):
        return True
    return bool(health.get("ingest_exhausted"))


def should_keep_on_library_maintenance(
    market_id: str,
    health: dict[str, Any],
    *,
    policy: dict[str, Any] | None = None,
) -> bool:
    """True when the shared maintenance workflow should deepen this market.

    Live raw parity or leftover exhaustion always qualify. Admitted learning
    markets stay on the loop even after a screen or discovery pass adds
    buy-tier names and live parity dips — that is how new stocks stay in
    view. A still-sprinting focus market does not qualify just because it
    remains on a stale ``ingest_parity_markets`` list.
    """
    if ingest_parity_met(health) or bool(health.get("ingest_exhausted")):
        return True
    from value_investor.market_shard_admission import admitted_learning_markets_for_policy

    admitted = set(admitted_learning_markets_for_policy(policy))
    mid = str(market_id or "").strip()
    if mid not in admitted:
        return False
    focus = str((policy or {}).get("focus_market") or "").strip()
    return mid != focus


def should_run_parallel_sprint_ingest(
    market_id: str,
    health: dict[str, Any],
    *,
    policy: dict[str, Any],
    parallel_stream: int = 1,
) -> bool:
    """Whether a parallel sprint market should run automated ingest."""
    if market_id not in list_library_ingest_parallel_sprint_markets(
        policy=policy,
        parallel_stream=parallel_stream,
    ):
        return False
    return not sprint_ingest_complete(health)


def evaluate_library_ingest_dispatch(
    market_id: str,
    *,
    library_root: Path = DEFAULT_LIBRARY_ROOT,
    policy_path: Path = DEFAULT_POLICY_PATH,
    policy: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Decide ingest cadence from **filing parity** on the focus market.

    Sprint (high tempo) while FTSE-standard filing gaps remain; maintenance once
    unmeasured, zero-body, thin-body, and ``indexed_without_body`` are all zero.
    When leftover thin/IWB names are parked as exhausted, sprint stops so the
    effort cascade can move on; unparked names still run FTSE-volume
    maintenance (discovery + deepen). True raw parity is unchanged.
    Phase 3 readiness is informational only — ladder/shard crons continue
    separately during maintenance.
    """
    library_root = Path(library_root)
    policy = policy if policy is not None else load_policy(policy_path)
    phase = evaluate_market_phase(
        market_id,
        library_root=library_root,
        policy=policy,
    )
    health = snapshot_library_buy_tier_filing_health(
        market_id,
        library_root=library_root,
        policy=policy,
    )
    gaps = library_ingest_filing_gaps(health)
    parity = ingest_parity_met(health)
    exhausted = bool(health.get("ingest_exhausted")) and not parity
    parked = [str(t).strip() for t in (health.get("parked_tickers") or []) if str(t).strip()]

    if parity:
        mode = MODE_MAINTENANCE
        reason = (
            "Ingest parity met — focus on daily maintenance; Phase 3 ladder continues separately"
        )
        config = MAINTENANCE_CONFIG
    elif exhausted:
        mode = MODE_EXHAUSTED
        sample = ", ".join(parked[:8]) if parked else "leftover thin/IWB"
        reason = (
            "Ingest avenues exhausted — parked "
            f"{len(parked)} leftover thin/IWB name(s) ({sample}); "
            "sprint stops so the cascade can move on; unparked names stay on "
            "FTSE-volume maintenance"
        )
        config = EXHAUSTED_CONFIG
    else:
        mode = MODE_SPRINT
        reason = (
            f"Ingest sprint: FTSE-standard depth gaps "
            f"(unmeasured={health.get('unmeasured_buy_tier')}, "
            f"zero_body={health.get('zero_body_buy_tier')}, "
            f"thin={health.get('thin_body_buy_tier')}, "
            f"indexed_without_body={health.get('indexed_without_body')})"
        )
        config = SPRINT_CONFIG

    focus_id = str(policy.get("focus_market") or "").strip()
    is_head = bool(focus_id) and market_id == focus_id
    unfilled = filing_names_unfilled(health)
    ceiling = int(SPRINT_CONFIG["max_targets"])
    # Head sees the full name pool (the job ceiling). Spares subtract
    # head_unfilled later; this width does not hold the unused ceiling or the
    # workflow's missing-output fallback of 12.
    slot_width = priority_slot_width(
        unfilled=unfilled,
        host_budget_left=ceiling,
        time_left_seconds=HEAD_SPRINT_RUNTIME_SECONDS,
        kind=KIND_FILING_BODY,
        job_ceiling=ceiling,
    )
    reported_targets = int(config["max_targets"])
    if mode == MODE_SPRINT and is_head:
        reported_targets = slot_width

    return {
        "market_id": market_id,
        "focus_market": str(policy.get("focus_market") or market_id),
        "mode": mode,
        "reason": reason,
        "ingest_parity_met": parity,
        "ingest_exhausted": exhausted,
        "ingest_sprint_complete": sprint_ingest_complete(health),
        "parked_tickers": parked,
        "phase3_ready": bool(phase.get("phase3_ready")),
        "current_phase": int(phase.get("current_phase") or 0),
        "next_phase": int(phase.get("next_phase") or 0),
        "phase_blockers": list(phase.get("blockers") or []),
        "filing_health": health,
        "filing_gaps": gaps,
        "max_daily_successes": int(config["max_daily_successes"]),
        "max_targets": reported_targets,
        "priority_slot_width": slot_width if is_head else None,
        "priority_slot_unfilled": unfilled if is_head else None,
        "priority_slot_ceiling": ceiling if is_head else None,
        "cron_morning": bool(config["cron_morning"]),
        "cron_afternoon": bool(config["cron_afternoon"]),
        "cron_midafternoon": bool(config["cron_midafternoon"]),
        "cron_evening": bool(config["cron_evening"]),
        "cron_ladder_weekday": bool(config["cron_ladder_weekday"]),
        "cron_maintenance": bool(config.get("cron_maintenance")),
        "should_run_sprint_ingest": mode == MODE_SPRINT,
        # Focus-market meaning only: this name is in maintenance/exhausted mode.
        # Shared workflow enablement is should_run_library_maintenance after enrich.
        "should_run_maintenance_ingest": mode in {MODE_MAINTENANCE, MODE_EXHAUSTED},
        # Back-compat for euro-ingest-loop gate (sprint workflow only).
        "should_run_ingest": mode == MODE_SPRINT,
        "evaluated_at": datetime.now(UTC).isoformat(),
    }


def enrich_library_ingest_dispatch(
    evaluation: dict[str, Any],
    *,
    library_root: Path = DEFAULT_LIBRARY_ROOT,
    policy_path: Path = DEFAULT_POLICY_PATH,
    policy: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Attach maintenance + parallel sprint rollup fields to a focus dispatch row."""
    library_root = Path(library_root)
    policy = policy if policy is not None else load_policy(policy_path)
    evaluation["maintenance_markets"] = list_library_ingest_maintenance_markets(
        library_root=library_root,
        policy_path=policy_path,
        policy=policy,
    )
    evaluation["ingest_exhausted_markets"] = [
        str(m).strip() for m in (policy.get(INGEST_EXHAUSTED_MARKETS_KEY) or []) if str(m).strip()
    ]
    for parallel_stream in sorted(PARALLEL_SPRINT_POLICY_KEYS):
        suffix = "" if parallel_stream == 1 else f"_{parallel_stream}"
        parallel = list_library_ingest_parallel_sprint_markets(
            policy=policy,
            parallel_stream=parallel_stream,
        )
        evaluation[f"parallel_sprint{suffix}_markets"] = parallel
        parallel_status: list[dict[str, Any]] = []
        for market_id in parallel:
            row = evaluate_library_ingest_dispatch(
                market_id,
                library_root=library_root,
                policy_path=policy_path,
                policy=policy,
            )
            health = row.get("filing_health") or snapshot_library_buy_tier_filing_health(
                market_id,
                library_root=library_root,
            )
            row["should_run_parallel_ingest"] = should_run_parallel_sprint_ingest(
                market_id,
                health,
                policy=policy,
                parallel_stream=parallel_stream,
            )
            parallel_status.append(row)
        evaluation[f"parallel_sprint{suffix}_status"] = parallel_status
    evaluation["sprint_markets"] = list_library_ingest_sprint_markets(
        library_root=library_root,
        policy_path=policy_path,
        policy=policy,
    )
    evaluation["market_queue"] = list(policy.get("market_queue") or [])
    evaluation["ingest_cascade"] = evaluate_ingest_cascade(
        policy,
        head_at_parity=bool(evaluation.get("ingest_sprint_complete")),
    ).to_dict()
    evaluation.update(
        _scheduler_stream_markets(evaluation, policy=policy, library_root=library_root)
    )
    return apply_library_maintenance_schedule(evaluation)


def _scheduler_stream_markets(
    evaluation: dict[str, Any],
    *,
    policy: dict[str, Any],
    library_root: Path,
) -> dict[str, list[str]]:
    """Fill-down markets per spare stream so GHA gates on real queue work."""
    from value_investor.library_ingest_cascade import head_market_id
    from value_investor.library_ingest_scheduler import fill_down_markets

    head = head_market_id(policy)
    needing: list[str] = []
    seen: set[str] = set()
    for parallel_stream in sorted(PARALLEL_SPRINT_POLICY_KEYS):
        suffix = "" if parallel_stream == 1 else f"_{parallel_stream}"
        for row in evaluation.get(f"parallel_sprint{suffix}_status") or []:
            if not row.get("should_run_parallel_ingest"):
                continue
            mid = str(row.get("market_id") or "").strip()
            if mid and mid not in seen:
                needing.append(mid)
                seen.add(mid)
    for name in sprint_expansion_market_order(policy):
        if not name or name == head or name in seen:
            continue
        health = snapshot_library_buy_tier_filing_health(
            name, library_root=library_root, policy=policy
        )
        if not sprint_ingest_complete(health):
            needing.append(name)
            seen.add(name)
    attached: dict[str, list[str]] = {}
    for parallel_stream in sorted(PARALLEL_SPRINT_POLICY_KEYS):
        attached[f"scheduler_stream_{parallel_stream}_markets"] = fill_down_markets(
            parallel_stream, policy=policy, needing=needing
        )
    return attached


def evaluate_euro_ingest_dispatch(
    *,
    market_id: str = DEFAULT_MARKET_ID,
    library_root: Path = DEFAULT_LIBRARY_ROOT,
    policy_path: Path = DEFAULT_POLICY_PATH,
    policy: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Evaluate dispatch for ``market_id`` (defaults to focus or euro_depth)."""
    policy = policy if policy is not None else load_policy(policy_path)
    focus = str(policy.get("focus_market") or market_id or DEFAULT_MARKET_ID)
    target = market_id if market_id else focus
    if target != focus and market_id == DEFAULT_MARKET_ID:
        target = focus
    evaluation = evaluate_library_ingest_dispatch(
        target,
        library_root=library_root,
        policy_path=policy_path,
        policy=policy,
    )
    return enrich_library_ingest_dispatch(
        evaluation,
        library_root=library_root,
        policy_path=policy_path,
        policy=policy,
    )


def list_library_ingest_parallel_sprint_markets(
    *,
    policy: dict[str, Any] | None = None,
    policy_path: Path = DEFAULT_POLICY_PATH,
    parallel_stream: int = 1,
) -> list[str]:
    """
    Markets in a parallel sprint stream that run ingest alongside focus.

    Focus market sprint is handled by ``euro-ingest-loop.yml``; stream 1/2 lists
    front-start queue markets (e.g. sp500, asx200 while euro_depth finishes).
    """
    policy = policy if policy is not None else load_policy(policy_path)
    focus = str(policy.get("focus_market") or "").strip()
    policy_key = PARALLEL_SPRINT_POLICY_KEYS.get(parallel_stream, "ingest_parallel_sprint")
    parallel = [str(m).strip() for m in (policy.get(policy_key) or []) if str(m).strip()]
    return sorted({m for m in parallel if m and m != focus})


def parallel_sprint_stream_for_market(
    market_id: str,
    *,
    policy: dict[str, Any] | None = None,
    policy_path: Path = DEFAULT_POLICY_PATH,
) -> int | None:
    """Return parallel sprint stream (1 or 2) containing ``market_id``, else None."""
    policy = policy if policy is not None else load_policy(policy_path)
    mid = str(market_id or "").strip()
    if not mid:
        return None
    for parallel_stream in sorted(PARALLEL_SPRINT_POLICY_KEYS):
        if mid in list_library_ingest_parallel_sprint_markets(
            policy=policy,
            parallel_stream=parallel_stream,
        ):
            return parallel_stream
    return None


def all_parallel_sprint_market_ids(
    *,
    policy: dict[str, Any] | None = None,
    policy_path: Path = DEFAULT_POLICY_PATH,
) -> set[str]:
    """All markets assigned to any parallel sprint stream."""
    policy = policy if policy is not None else load_policy(policy_path)
    out: set[str] = set()
    for parallel_stream in sorted(PARALLEL_SPRINT_POLICY_KEYS):
        out.update(
            list_library_ingest_parallel_sprint_markets(
                policy=policy,
                parallel_stream=parallel_stream,
            )
        )
    return out


def sprint_expansion_market_order(policy: dict[str, Any]) -> list[str]:
    """Committed queue first, then code default queue — progressive epoch-0 expansion order."""
    from value_investor.agent_model_policy import DEFAULT_MARKET_QUEUE

    seen: set[str] = set()
    ordered: list[str] = []
    for raw in [*list(policy.get("market_queue") or []), *list(DEFAULT_MARKET_QUEUE)]:
        mid = str(raw or "").strip()
        if mid and mid not in seen:
            seen.add(mid)
            ordered.append(mid)
    return ordered


def ensure_market_queue_membership(policy: dict[str, Any], market_id: str) -> bool:
    """Append ``market_id`` to ``market_queue`` when absent. Returns True if policy changed."""
    mid = str(market_id or "").strip()
    if not mid:
        return False
    queue = [str(m).strip() for m in (policy.get("market_queue") or []) if str(m).strip()]
    if mid in queue:
        return False
    queue.append(mid)
    policy["market_queue"] = queue
    return True


def next_parallel_sprint_queue_market(
    policy: dict[str, Any],
    *,
    library_root: Path = DEFAULT_LIBRARY_ROOT,
    vacating: str | None = None,
) -> str | None:
    """
    Next market that still needs sprint deepen for a parallel stream.

    Walks ``market_queue`` then the default expansion roster (see
    ``sprint_expansion_market_order``) so spare slots can front-start
    graduated-but-not-yet-admitted books when the committed queue is
    sprint-complete.

    Skips focus, markets already in a parallel stream (except ``vacating``),
    and markets at ``sprint_ingest_complete`` (raw parity or parked exhaustion).
    """
    library_root = Path(library_root)
    focus = str(policy.get("focus_market") or "").strip()
    occupied = all_parallel_sprint_market_ids(policy=policy)
    if vacating:
        occupied.discard(str(vacating).strip())
    vacating_id = str(vacating or "").strip()
    for market_id in sprint_expansion_market_order(policy):
        if not market_id or market_id == focus or market_id == vacating_id or market_id in occupied:
            continue
        health = snapshot_library_buy_tier_filing_health(
            market_id,
            library_root=library_root,
            policy=policy,
        )
        if sprint_ingest_complete(health):
            continue
        return market_id
    return None


def _parallel_sprint_policy_key(parallel_stream: int) -> str:
    return PARALLEL_SPRINT_POLICY_KEYS.get(parallel_stream, "ingest_parallel_sprint")


def replace_parallel_sprint_market(
    policy: dict[str, Any],
    *,
    parallel_stream: int,
    from_market: str,
    to_market: str | None,
) -> tuple[dict[str, Any], list[str]]:
    """Remove ``from_market`` from a stream list; append ``to_market`` when set."""
    key = _parallel_sprint_policy_key(parallel_stream)
    current = [str(m).strip() for m in (policy.get(key) or []) if str(m).strip()]
    updated = [m for m in current if m != str(from_market).strip()]
    if to_market:
        nxt = str(to_market).strip()
        if nxt and nxt not in updated:
            updated.append(nxt)
    policy[key] = updated
    return policy, updated


def list_library_ingest_sprint_markets(
    *,
    library_root: Path = DEFAULT_LIBRARY_ROOT,
    policy_path: Path = DEFAULT_POLICY_PATH,
    policy: dict[str, Any] | None = None,
) -> list[str]:
    """All markets that should run sprint ingest (focus + parallel with filing gaps)."""
    library_root = Path(library_root)
    policy = policy if policy is not None else load_policy(policy_path)
    focus = str(policy.get("focus_market") or "").strip()
    markets: list[str] = []
    if focus:
        health = snapshot_library_buy_tier_filing_health(
            focus,
            library_root=library_root,
            policy=policy,
        )
        if not sprint_ingest_complete(health):
            markets.append(focus)
    for parallel_stream in sorted(PARALLEL_SPRINT_POLICY_KEYS):
        for market_id in list_library_ingest_parallel_sprint_markets(
            policy=policy,
            parallel_stream=parallel_stream,
        ):
            if market_id in markets:
                continue
            health = snapshot_library_buy_tier_filing_health(
                market_id,
                library_root=library_root,
                policy=policy,
            )
            if not sprint_ingest_complete(health):
                markets.append(market_id)
    return markets


def list_library_ingest_maintenance_markets(
    *,
    library_root: Path = DEFAULT_LIBRARY_ROOT,
    policy_path: Path = DEFAULT_POLICY_PATH,
    policy: dict[str, Any] | None = None,
) -> list[str]:
    """Admitted, exhausted, or live-parity markets for FTSE-volume deepen.

    Admitted names stay listed when a later screen adds buy-tier gaps.
    Sprinting focus is omitted unless live parity or exhaustion is true.
    """
    library_root = Path(library_root)
    policy = policy if policy is not None else load_policy(policy_path)
    candidates: set[str] = {
        str(m).strip() for m in (policy.get("ingest_parity_markets") or []) if str(m).strip()
    }
    candidates.update(
        str(m).strip() for m in (policy.get(INGEST_EXHAUSTED_MARKETS_KEY) or []) if str(m).strip()
    )
    focus = str(policy.get("focus_market") or "").strip()
    if focus:
        candidates.add(focus)
    from value_investor.market_shard_admission import admitted_learning_markets_for_policy

    candidates.update(admitted_learning_markets_for_policy(policy))
    markets: list[str] = []
    for market_id in sorted(candidates):
        health = snapshot_library_buy_tier_filing_health(
            market_id,
            library_root=library_root,
            policy=policy,
        )
        if should_keep_on_library_maintenance(market_id, health, policy=policy):
            markets.append(market_id)
    return markets


def write_euro_ingest_dispatch(
    evaluation: dict[str, Any],
    *,
    path: Path = DEFAULT_DISPATCH_PATH,
) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json(path, evaluation, compact=False)
    return path


def refresh_euro_ingest_dispatch(
    *,
    market_id: str = DEFAULT_MARKET_ID,
    library_root: Path = DEFAULT_LIBRARY_ROOT,
    policy_path: Path = DEFAULT_POLICY_PATH,
    dispatch_path: Path = DEFAULT_DISPATCH_PATH,
    sync_cron: bool = False,
    reconcile_parallel: bool = True,
) -> dict[str, Any]:
    """Evaluate, persist dispatch state, and optionally sync cron-job.org toggles."""
    if reconcile_parallel:
        try:
            from value_investor.library_ingest_maintenance import reconcile_parallel_sprint_queues

            reconcile_parallel_sprint_queues(
                library_root=library_root,
                policy_path=policy_path,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("Parallel sprint reconcile before dispatch refresh failed: %s", exc)
    evaluation = evaluate_euro_ingest_dispatch(
        market_id=market_id,
        library_root=library_root,
        policy_path=policy_path,
    )
    write_euro_ingest_dispatch(evaluation, path=dispatch_path)
    if sync_cron:
        from value_investor.cron_job_org_api import CronApiCallCounter
        from value_investor.epoch0_weekday_cron import ensure_epoch0_weekday_crons_for_policy
        from value_investor.euro_ingest_cron_sync import (
            list_cron_jobs,
            sync_euro_ingest_cron_jobs,
        )

        CronApiCallCounter.reset()
        try:
            jobs = list_cron_jobs()
        except Exception as exc:  # noqa: BLE001
            logger.warning("Euro ingest cron list failed: %s", exc)
            jobs = None
        try:
            evaluation["cron_sync"] = sync_euro_ingest_cron_jobs(evaluation, jobs=jobs)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Euro ingest cron sync failed: %s", exc)
            evaluation["cron_sync"] = {"error": str(exc)}
        try:
            policy = load_policy(policy_path)
            if jobs is None:
                evaluation["epoch0_cron_sync"] = {
                    "skipped": True,
                    "reason": "cron-job.org list unavailable (often 429)",
                }
            else:
                evaluation["epoch0_cron_sync"] = ensure_epoch0_weekday_crons_for_policy(
                    policy, jobs=jobs, update_existing=False
                )
        except Exception as exc:  # noqa: BLE001
            logger.warning("Epoch-0 weekday cron ensure failed: %s", exc)
            evaluation["epoch0_cron_sync"] = {"error": str(exc)}
    try:
        from value_investor.market_status import write_market_status

        evaluation["market_status_path"] = str(
            write_market_status(
                library_root=library_root,
                policy_path=policy_path,
            )
        )
    except Exception as exc:  # noqa: BLE001 — dashboard sidecar must not fail ingest
        logger.warning("Market status refresh skipped: %s", exc)
        evaluation["market_status_error"] = str(exc)
    return evaluation


def load_euro_ingest_dispatch(*, path: Path = DEFAULT_DISPATCH_PATH) -> dict[str, Any] | None:
    path = Path(path)
    if not path.exists():
        return None
    try:
        return read_json(path)
    except (OSError, ValueError, TypeError):
        return None


def apply_library_maintenance_schedule(evaluation: dict[str, Any]) -> dict[str, Any]:
    """Keep shared maintenance crons on whenever any market needs that workflow.

    Focus sprint mode only controls euro-ingest-loop slots. The library
    maintenance workflow is shared by admitted / exhausted / parity markets
    and must not turn off just because the focus market is still sprinting.
    """
    markets = [
        str(m).strip() for m in (evaluation.get("maintenance_markets") or []) if str(m).strip()
    ]
    evaluation["maintenance_markets"] = markets
    needs_library = bool(markets)
    evaluation["should_run_library_maintenance"] = needs_library
    evaluation["cron_maintenance"] = bool(evaluation.get("cron_maintenance")) or needs_library
    return evaluation


EURO_SPRINT_CRON_FIELDS = (
    "cron_morning",
    "cron_afternoon",
    "cron_midafternoon",
    "cron_evening",
)


def euro_sprint_cron_slots_promised(evaluation: dict[str, Any] | None = None) -> bool:
    """True when cron-job.org euro sprint slots should fire (focus market sprinting).

    When false (maintenance / exhausted / idle), library-ingest-maintenance owns
    deepen and GitHub ``schedule`` backups for euro-ingest-loop are not a freshness
    promise.
    """
    row = evaluation if evaluation is not None else load_euro_ingest_dispatch()
    if not row:
        return True
    return any(bool(row.get(field)) for field in EURO_SPRINT_CRON_FIELDS)


def cron_enabled_for_dispatch(evaluation: dict[str, Any]) -> dict[str, bool]:
    maintenance = bool(evaluation.get("cron_maintenance")) or bool(
        evaluation.get("should_run_library_maintenance")
    )
    return {
        "morning": bool(evaluation.get("cron_morning")),
        "afternoon": bool(evaluation.get("cron_afternoon")),
        "midafternoon": bool(evaluation.get("cron_midafternoon")),
        "evening": bool(evaluation.get("cron_evening")),
        "ladder_weekday": bool(evaluation.get("cron_ladder_weekday")),
        "maintenance": maintenance,
        "maintenance_afternoon": maintenance,
        "maintenance_midafternoon": maintenance,
        "maintenance_evening": maintenance,
    }


__all__ = [
    "DEFAULT_DISPATCH_PATH",
    "PARALLEL_SPRINT_POLICY_KEYS",
    "EURO_INGEST_CRON_TITLES",
    "FTSE_MAINTENANCE_MAX_BODIES",
    "FTSE_MAINTENANCE_MAX_DAILY_SUCCESSES",
    "FTSE_MAINTENANCE_MAX_RUNTIME_SECONDS",
    "FTSE_MAINTENANCE_MAX_TARGETS",
    "EXHAUSTED_CONFIG",
    "INGEST_EXHAUSTED_MARKETS_KEY",
    "MAINTENANCE_CONFIG",
    "MODE_EXHAUSTED",
    "MODE_IDLE",
    "MODE_MAINTENANCE",
    "MODE_SPRINT",
    "SPRINT_CONFIG",
    "apply_library_maintenance_schedule",
    "EURO_SPRINT_CRON_FIELDS",
    "cron_enabled_for_dispatch",
    "euro_sprint_cron_slots_promised",
    "evaluate_euro_ingest_dispatch",
    "evaluate_library_ingest_dispatch",
    "PARALLEL_SPRINT_POLICY_KEYS",
    "enrich_library_ingest_dispatch",
    "ingest_parity_met",
    "list_library_ingest_maintenance_markets",
    "list_library_ingest_parallel_sprint_markets",
    "all_parallel_sprint_market_ids",
    "ensure_market_queue_membership",
    "next_parallel_sprint_queue_market",
    "sprint_expansion_market_order",
    "parallel_sprint_stream_for_market",
    "replace_parallel_sprint_market",
    "list_library_ingest_sprint_markets",
    "load_euro_ingest_dispatch",
    "refresh_euro_ingest_dispatch",
    "should_run_parallel_sprint_ingest",
    "snapshot_library_buy_tier_filing_health",
    "should_keep_on_library_maintenance",
    "sprint_ingest_complete",
    "write_euro_ingest_dispatch",
]
